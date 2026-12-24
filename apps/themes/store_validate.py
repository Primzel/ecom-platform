"""Upload lint for store-tier theme packages: the first layer. Rejects unsafe content with line-numbered errors; the
render-time guard (apps.themes.safe_template) is the second layer and does not rely on this one.

Templates are only compiled, with the store tag libraries, never rendered. All data is untrusted: nothing here raises
on bad content.
"""
import html
import posixpath
import re
from bisect import bisect_left, bisect_right
from dataclasses import asdict, dataclass
from fnmatch import fnmatchcase
from functools import lru_cache
from html.parser import HTMLParser

from django.conf import settings
from django.template import Engine, TemplateSyntaxError
from django.template.backends.django import get_installed_libraries
from django.template.base import DebugLexer, Node, NodeList, Template, TokenType, VariableNode
from django.template.loader_tags import ExtendsNode as LoaderExtendsNode, IncludeNode
from django.utils.functional import Promise

from apps.themes.safe_template import is_denied_name, is_request_body, iter_filter_expressions, iter_variables

# Checked on lexer tokens, not nodes: Django 5.x no longer has {% ssi %}, so it never compiles to a node.
FORBIDDEN_TAGS = frozenset({'debug', 'ssi', 'templatetag'})
FORBIDDEN_FILTERS = frozenset({'pprint', 'stringformat'})
DICTSORT_FILTERS = frozenset({'dictsort', 'dictsortreversed'})
ALWAYS_REFUSED_PREFIXES = ('admin/', 'dashboard/', 'oscar/dashboard/')
# Linear, anchored patterns (no nested quantifiers).
JS_RE = re.compile(r'\beval\s*\(|\bnew\s+Function\s*\(|(?<![\w.])Function\s*\(|document\s*\.\s*cookie'
                   r'|\bimportScripts\s*\(')
NONCE_RE = re.compile(r'csp_nonce')
_STR = r"""(?:"(?:[^"\\]|\\.)*"|'(?:[^'\\]|\\.)*')"""
# A whole {{ }} that is one string literal, optionally translated: "x", 'x', _("x").
PURE_LITERAL_RE = re.compile(r'^\s*(?:_\(\s*(' + _STR + r')\s*\)|(' + _STR + r'))\s*$', re.S)
FORBIDDEN_ELEMENTS = frozenset({'base'})
# Elements whose content a browser parses differently from Python's HTMLParser (or hides), so a scan can't vouch for it.
FORBIDDEN_MARKUP_ELEMENTS = frozenset({'noscript', 'textarea', 'style', 'xmp', 'plaintext', 'iframe', 'object',
                                       'embed', 'template'})
# Filters that edit a string literal into something else: {{ "ab"|add:"cd" }} builds text the scan never sees.
DYNAMIC_LITERAL_FILTERS = frozenset({'add', 'cut', 'slice', 'make_list', 'join', 'center', 'ljust', 'rjust',
                                     'stringformat'})
# Third reconstruction pass: template output is replaced by a marker saying where it came from.
MARKER_BAD = '\x00'      # output of unknown origin
MARKER_URL = '\x01'      # output known to be a URL: {% url %}, {% static %}, a *_url / get_absolute_url variable
MARKER_STRUCT = '\x02'   # a tag that outputs nothing itself: if, for, with, block...
MARKER_SAFE = '\x03'     # output of |safe (unescaped rich text)
MARKER_RE = re.compile(r'[\x00-\x03]')
MARKER_TAG_RE = re.compile(r'</?[a-zA-Z0-9]*[\x00-\x03]')
SAFE_LAST_RE = re.compile(r'\|\s*safe\s*$')
# Store-edited rich-text fields whose value may be output with |safe, and only as the sole filter on a {{ }}.
RICH_TEXT_FIELDS = frozenset({'description', 'content', 'body_html', 'html'})
STRUCTURAL_TAGS = frozenset({'if', 'elif', 'else', 'endif', 'for', 'endfor', 'empty', 'with', 'endwith', 'block',
                             'endblock', 'load', 'extends', 'spaceless', 'endspaceless', 'autoescape',
                             'endautoescape', 'ifchanged', 'endifchanged', 'endblocktrans', 'endblocktranslate',
                             'plural'})
URL_TAGS = frozenset({'url', 'static', 'theme_static'})
URL_VAR_RE = re.compile(r"""^\s*([A-Za-z_][\w.]*)\s*(?:\|\s*(?:urlencode|iriencode)\s*(?::\s*(?:"[^"]*"|'[^']*'))?\s*)*$""")
URL_ATTRS = frozenset({'href', 'src', 'action', 'formaction', 'poster', 'data', 'xlink:href', 'srcset', 'ping'})
URL_LEAD_RE = re.compile(r'^[\x02\x04-\x20\x7f]*')
URL_PREFIX_RE = re.compile(r'^(?:/|#|\?|https?://|mailto:|tel:)', re.I)
BOOLEAN_ATTRS = 'selected|checked|disabled|required|hidden|readonly|multiple|open'
BOOLEAN_BRANCH_RE = re.compile(r"""(?:\s*(?:%s)(?![\w-])(?:=(?:"[^"<>]*"|'[^'<>]*'))?)*\s*""" % BOOLEAN_ATTRS, re.I)
TITLE_OPEN_RE = re.compile(r'<title\b', re.I)
OPENER_RE = re.compile(r'\{[{%#]')
CLOSERS = {'{{': '}}', '{%': '%}', '{#': '#}'}
MAX_LINE_LENGTH = 8192
SCHEME_RE = re.compile(r'^(?:[a-z][a-z0-9+.\-]*:|//)')
CONTROL_RE = re.compile(r'[\x00-\x20\x7f]+')
# Compacted (whitespace/control stripped, unescaped, lowercase) literal text that is a script scheme or srcdoc attribute.
LITERAL_SCHEME_RE = re.compile(r'(?:javascript|vbscript):|srcdoc=')
WITH_LITERAL_CHARS = frozenset('<>"\'=')
WITH_SCHEME_RE = re.compile(r'(?:javascript|vbscript):|^data:')


@dataclass(frozen=True)
class LintError:
    path: str
    line: int
    rule: str
    message: str

    def as_dict(self):
        return asdict(self)


def _newlines(text):
    return [i for i, ch in enumerate(text) if ch == '\n']


def _line_at(newlines, offset):
    return bisect_left(newlines, offset) + 1


@lru_cache(maxsize=8)
def _lint_engine(allowed):
    libraries = {name: path for name, path in get_installed_libraries().items() if name in allowed}
    return Engine(debug=True, libraries=libraries)


def _node_line(node):
    token = getattr(node, 'token', None)
    return getattr(token, 'lineno', None) or 1


def _check_tokens(path, tokens, errors):
    """{% load %} outside the store allow-list and forbidden tags. Reads lexer tokens, so tags inside comments or
    verbatim blocks are flagged too (conservative) but text that merely looks like a tag is not."""
    allowed = settings.THEME_STORE_ALLOWED_TAG_LIBRARIES
    found = False
    for token in tokens:
        if token.token_type != TokenType.BLOCK:
            continue
        bits = token.contents.split()
        if bits and bits[0] == 'autoescape' and bits[1:2] != ['on']:
            errors.append(LintError(path, token.lineno, 'unsafe-output',
                                    '{% autoescape %} may only be switched on in store themes.'))
        if bits and bits[0] == 'filter':
            errors.append(LintError(path, token.lineno, 'dynamic-markup',
                                    '{% filter %} blocks rewrite rendered markup and are not allowed.'))
        if bits and bits[0] in FORBIDDEN_TAGS:
            errors.append(LintError(path, token.lineno, 'forbidden-tag',
                                    f'{{% {bits[0]} %}} is not allowed in store themes.'))
        if not bits or bits[0] != 'load':
            continue
        names = [bits[-1]] if len(bits) >= 4 and bits[-2] == 'from' else bits[1:]
        for name in names:
            if name not in allowed:
                found = True
                errors.append(LintError(path, token.lineno, 'tag-library',
                                        f'Tag library {name!r} is not available to store themes.'))
    return found


def _glob_match(name, pattern):
    """fnmatch per path segment: `*` never crosses a `/`."""
    parts, pattern_parts = name.split('/'), pattern.split('/')
    return len(parts) == len(pattern_parts) and all(fnmatchcase(a, b) for a, b in zip(parts, pattern_parts))


def _template_name(own, name):
    """(normalised name, refusal reason or None) for a literal include/extends target."""
    clean = posixpath.normpath(name) if name else ''
    if not name or '\\' in name or '\x00' in name or clean.startswith('/') or clean == '..' or clean.startswith('../') \
            or '/../' in f'/{name}/':
        return clean, 'is not a safe template path'
    if clean.startswith(ALWAYS_REFUSED_PREFIXES):
        return clean, 'is a platform administration template'
    if f'templates/{clean}' in own:
        return clean, None
    if any(_glob_match(clean, pattern) for pattern in settings.THEME_STORE_PUBLIC_TEMPLATES):
        return clean, None
    return clean, 'is neither a template in this theme nor a public platform template'


def _check_target(path, node, own, errors, skip):
    kind = 'include' if isinstance(node, IncludeNode) else 'extends'
    expression = node.template if isinstance(node, IncludeNode) else node.parent_name
    line = _node_line(node)
    skip.add(id(expression))
    if isinstance(expression.var, str) is False or expression.filters:
        errors.append(LintError(path, line, 'include-target',
                                f'{{% {kind} %}} must name its template with a string literal.'))
        return
    _, reason = _template_name(own, expression.var)
    if reason:
        errors.append(LintError(path, line, 'include-target', f'{{% {kind} {expression.var!r} %}} {reason}.'))


def _owned_expressions(nodes):
    """Yield (node, variables, filter expressions) with every expression attributed to the deepest node holding it."""
    seen = set()
    for node in reversed(nodes):  # preorder reversed: descendants before ancestors
        shallow = [value for key, value in vars(node).items() if key != 'token']
        variables = [v for v in iter_variables(shallow) if id(v) not in seen]
        filters = [f for f in iter_filter_expressions(shallow) if id(f) not in seen]
        seen.update(id(v) for v in variables)
        seen.update(id(f) for f in filters)
        yield node, variables, filters


def _check_filter(path, line, expression, errors):
    for func, args in expression.filters:
        name = getattr(func, '__name__', '')
        if name in FORBIDDEN_FILTERS:
            errors.append(LintError(path, line, 'forbidden-filter', f'The |{name} filter is not allowed.'))
        elif name in DICTSORT_FILTERS:
            for lookup, arg in args:
                dotted = (len(getattr(arg, 'lookups', None) or ()) > 1) if lookup else '.' in str(arg)
                if dotted:
                    errors.append(LintError(path, line, 'forbidden-filter',
                                            f'|{name} may not sort by a dotted key.'))


def _literal_of(expression):
    """The string a FilterExpression is made of when it is a plain literal (translated or not), else None."""
    var = expression.var
    return _text_of(var) if _text_of(var) is not None else _text_of(getattr(var, 'literal', None))


def _text_of(value):
    """The source text of a plain or translated (lazy) string; None for anything else. A translated literal is
    judged by its msgid, which is what the theme author wrote."""
    if isinstance(value, Promise):
        args = getattr(value, '_proxy____args', None)
        return str(args[0]) if args and isinstance(args[0], str) else str(value)
    return str(value) if isinstance(value, str) else None


def _literal_is_markup(value):
    text = html.unescape(value)
    return '<' in text or '>' in text or bool(LITERAL_SCHEME_RE.search(CONTROL_RE.sub('', text).lower()))


def _check_literals(path, line, node, values, errors):
    """String literals (plain or translated, in {{ }}, filter and tag arguments) may not spell out markup or a script
    scheme. Plain words such as "Description" are fine."""
    if any(_literal_is_markup(value) for value in values):
        errors.append(LintError(path, line, 'literal-markup',
                                'String literals may not contain < > or script schemes (javascript:, vbscript:, srcdoc=).'))


def _check_unsafe_output(path, line, node, expression, errors):
    """|safeseq never; |safe only alone on a {{ }} whose last lookup is a store-edited rich-text field."""
    names = [getattr(func, '__name__', '') for func, _args in expression.filters]
    if 'safeseq' in names:
        errors.append(LintError(path, line, 'unsafe-output', 'The |safeseq filter is not allowed.'))
    if 'safe' not in names:
        return
    lookups = getattr(expression.var, 'lookups', None) or ()
    if not (isinstance(node, VariableNode) and expression is node.filter_expression and names == ['safe']
            and lookups[-1:] and lookups[-1] in RICH_TEXT_FIELDS):
        errors.append(LintError(path, line, 'unsafe-output',
                                '|safe is only allowed alone on a description, content, body_html or html field.'))


def _check_dynamic(path, line, node, expression, errors):
    """Filters that edit a literal into new text, and {% with %}/{% include with %} assignments carrying markup."""
    if _literal_of(expression) is not None:
        for func, _args in expression.filters:
            if getattr(func, '__name__', '') in DYNAMIC_LITERAL_FILTERS:
                errors.append(LintError(path, line, 'dynamic-markup',
                                        f'|{func.__name__} may not edit a string literal.'))
    extra = getattr(node, 'extra_context', None)
    if isinstance(extra, dict) and any(expression is value for value in extra.values()):
        value = _literal_of(expression)
        if value is not None and (WITH_LITERAL_CHARS & set(value) or value.lower().startswith('on')
                                  or WITH_SCHEME_RE.search(CONTROL_RE.sub('', html.unescape(value)).lower())):
            errors.append(LintError(path, line, 'dynamic-markup',
                                    'A literal assigned with `with` may not contain < > " \' =, a script/data: scheme, or start with "on".'))


def _check_nodes(path, template, own, errors):
    nodes = template.nodelist.get_nodes_by_type(Node)
    skip = set()  # include/extends names: judged by include-target, not literal-markup
    for node in nodes:
        if isinstance(node, (IncludeNode, LoaderExtendsNode)):
            _check_target(path, node, own, errors, skip)
    for node, variables, filters in _owned_expressions(nodes):
        line = _node_line(node)
        for variable in variables:
            lookups = getattr(variable, 'lookups', None) or ()
            bad = next((part for part in lookups if is_denied_name(part)), None)
            if bad is None and any(is_request_body(None, part, i, lookups[0]) for i, part in enumerate(lookups)):
                bad = 'body'
            if bad is not None:
                errors.append(LintError(path, line, 'variable',
                                        f'Variable lookup {bad!r} is not allowed in store themes.'))
        literals = [t for t in (_text_of(getattr(v, 'literal', None)) for v in variables) if t is not None]
        for expression in filters:
            _check_filter(path, line, expression, errors)
            _check_dynamic(path, line, node, expression, errors)
            _check_unsafe_output(path, line, node, expression, errors)
            if id(expression) not in skip:
                value = _literal_of(expression)
                literals += [value] if value is not None else []
                literals += [t for t in (_text_of(arg) for _func, args in expression.filters
                                         for lookup, arg in args if not lookup) if t is not None]
        _check_literals(path, line, node, literals, errors)


def _literal_text(contents):
    match = PURE_LITERAL_RE.match(contents)
    if not match:
        return None
    raw = match.group(1) or match.group(2)
    return re.sub(r'\\(.)', r'\1', raw[1:-1])


def _boolean_conditionals(tokens):
    """ids of the {% if %}/{% elif %}/{% else %}/{% endif %} tokens of flat conditionals whose every branch is only
    boolean attribute names (checked, selected...), so `<input {% if x %}checked{% endif %}>` is not dynamic markup."""
    transparent = set()
    for i, token in enumerate(tokens):
        if token.token_type != TokenType.BLOCK or token.contents.split()[:1] != ['if']:
            continue
        found, ok, j = [token], False, i + 1
        while j < len(tokens):
            nxt = tokens[j]
            head = nxt.contents.split()[:1] if nxt.token_type == TokenType.BLOCK else None
            if nxt.token_type == TokenType.TEXT and BOOLEAN_BRANCH_RE.fullmatch(nxt.contents):
                j += 1
            elif head in (['elif'], ['else']):
                found.append(nxt)
                j += 1
            elif head == ['endif']:
                found.append(nxt)
                ok = True
                break
            else:
                break
        if ok:
            transparent.update(id(t) for t in found)
    return transparent


def _marker(token, bits):
    """Pass-3 stand-in for a tag or variable that produces output."""
    if token.token_type == TokenType.VAR:
        if SAFE_LAST_RE.search(token.contents):
            return MARKER_SAFE
        match = URL_VAR_RE.match(token.contents)
        last = match.group(1).rsplit('.', 1)[-1] if match else ''
        return MARKER_URL if last == 'get_absolute_url' or last.endswith('url') else MARKER_BAD
    if bits and bits[0] in STRUCTURAL_TAGS:
        return MARKER_STRUCT
    if bits and bits[0] in URL_TAGS and bits[-2:-1] != ['as']:
        return MARKER_URL
    return MARKER_BAD


def _reconstruct(tokens, fill):
    """The text the browser would see if every template tag rendered as `fill` (None: a marker saying what kind of
    output it is): comments are dropped and a pure string-literal {{ }} is replaced by its value. Returns
    (text, pieces); pieces map offsets to source lines."""
    out, pieces, pos, in_comment = [], [], 0, False
    transparent = _boolean_conditionals(tokens)
    for token in tokens:
        kind, bits = token.token_type, None
        if kind == TokenType.BLOCK:
            bits = token.contents.split()
        if in_comment:
            in_comment = not (bits and bits[0] == 'endcomment')
            continue
        marker = _marker(token, bits) if fill is None and kind in (TokenType.VAR, TokenType.BLOCK) else fill
        if kind == TokenType.TEXT:
            text = token.contents
        elif kind == TokenType.COMMENT or id(token) in transparent:
            text = ''
        elif kind == TokenType.VAR:
            literal = _literal_text(token.contents)
            text = marker if literal is None else literal
        else:
            in_comment = bool(bits and bits[0] == 'comment')
            text = '' if in_comment else marker
            if bits and bits[0] in ('trans', 'translate'):
                try:
                    parts = token.split_contents()
                except TemplateSyntaxError:
                    parts = []
                literal = _literal_text(parts[1]) if len(parts) > 1 else None
                text = marker if literal is None else literal
        if text:
            pieces.append((pos, text, token.lineno))
            out.append(text)
            pos += len(text)
    return ''.join(out), pieces


class _MarkupScan(HTMLParser):
    """One tag-aware pass over reconstructed HTML. Collects (line, rule, message) findings."""

    def __init__(self, text, pieces, allow_doctype=True, check_unclosed=True):
        super().__init__(convert_charrefs=True)
        self.found = []
        self._text = text
        self._pieces = pieces
        self._starts = [start for start, _text, _line in pieces]
        self._rows = [0] + [i + 1 for i, ch in enumerate(text) if ch == '\n']
        self._script_line = None
        self._allow_doctype = allow_doctype
        self._check_unclosed = check_unclosed
        self._started = False

    def _offset_line(self, offset):
        index = bisect_right(self._starts, offset) - 1
        if index < 0:
            return 1
        start, text, line = self._pieces[index]
        return line + text.count('\n', 0, offset - start)

    def _line(self):
        row, col = self.getpos()
        return self._offset_line(self._rows[min(row, len(self._rows)) - 1] + col)

    def _add(self, rule, message, line=None):
        self.found.append((line or self._line(), rule, message))

    def handle_starttag(self, tag, attrs):
        self._tag(tag, attrs, False)

    def handle_startendtag(self, tag, attrs):
        self._tag(tag, attrs, True)

    def handle_endtag(self, tag):
        if tag == 'script':
            self._script_line = None

    def handle_data(self, data):
        if self._script_line is not None:
            if MARKER_RE.search(data):
                self._add('dynamic-markup', 'A <script> may not have template output in its body.', self._script_line)
            elif data.strip():
                self._add('inline-script', 'Inline <script> blocks are not allowed. Put the code in a static .js '
                          'file.', self._script_line)
        if MARKER_RE.sub('', data).strip():
            self._started = True

    def handle_comment(self, data):
        self._add('forbidden-markup', 'HTML comments are not allowed (use {# #}).')

    def handle_decl(self, decl):
        if not (self._allow_doctype and not self._started and decl.strip().lower() == 'doctype html'):
            self._add('forbidden-markup', 'Only a leading <!DOCTYPE html> declaration is allowed.')

    def unknown_decl(self, data):
        self._add('forbidden-markup', 'CDATA sections and declarations are not allowed.')

    def handle_pi(self, data):
        self._add('forbidden-markup', 'Processing instructions are not allowed.')

    def finish(self):
        self.close()
        if self._script_line is not None and self._check_unclosed:
            self._add('inline-script', '<script> has no closing tag.', self._script_line)
        for match in MARKER_TAG_RE.finditer(self._text):
            self._add('dynamic-markup', 'A tag name may not be built by template output.',
                      self._offset_line(match.start()))

    def _tag(self, tag, attrs, self_closing):
        self._started = True
        line = self._line()
        values = {}
        for name, value in attrs:
            value = value or ''
            values[name] = value
            if MARKER_RE.search(name):
                self._add('dynamic-markup', 'An attribute name may not be built by template output.', line)
            if MARKER_SAFE in value:
                self._add('unsafe-output', '|safe output may not be used inside an attribute value.', line)
            if name in URL_ATTRS and (MARKER_BAD in value or MARKER_URL in value):
                rest = URL_LEAD_RE.sub('', value)
                if rest[:1] != MARKER_URL and (rest[:1] == MARKER_BAD or not URL_PREFIX_RE.match(rest)):
                    self._add('dynamic-markup', f'{name}= must start with {{% url %}}, {{% static %}}, a *_url or '
                              'get_absolute_url variable, or a literal /, #, ?, http(s)://, mailto: or tel:.', line)
            if name.startswith('on'):
                self._add('inline-script', f'Inline event handler attribute {name!r} is not allowed.', line)
            if name == 'srcdoc':
                self._add('inline-script', 'srcdoc documents are not allowed.', line)
            if CONTROL_RE.sub('', value).lower().startswith(('javascript:', 'vbscript:')):
                self._add('inline-script', 'javascript: and vbscript: URLs are not allowed.', line)
        if tag in FORBIDDEN_MARKUP_ELEMENTS:
            self._add('forbidden-markup', f'<{tag}> is not allowed in store themes.', line)
        if tag in FORBIDDEN_ELEMENTS:
            self._add('forbidden-element', f'<{tag}> is not allowed in store themes.', line)
        if tag == 'meta' and CONTROL_RE.sub('', values.get('http-equiv', '')).lower() == 'refresh':
            self._add('forbidden-element', '<meta http-equiv="refresh"> is not allowed in store themes.', line)
        if tag == 'script':
            if SCHEME_RE.match(CONTROL_RE.sub('', values.get('src', '')).lower()):
                self._add('external-source', '<script> may only load files from the theme or the platform.', line)
            if self_closing:
                self._add('inline-script', '<script> has no closing tag.', line)
            else:
                self._script_line = line


def _check_titles(path, tokens, errors):
    """<title> is allowed with template output inside it (it renders as escaped text there), but the text may hold no
    `<`, and the tag must open and close outside any {% if %}/{% for %} branch."""
    in_title, depth, opened = False, 0, 1

    def fail(line, message):
        errors.append(LintError(path, line, 'forbidden-markup', message))

    for token in tokens:
        if token.token_type == TokenType.BLOCK:
            head = token.contents.split()[:1]
            if head in (['if'], ['for']):
                depth += 1
            elif head in (['endif'], ['endfor']):
                depth = max(depth - 1, 0)
            continue
        if token.token_type == TokenType.VAR and in_title and SAFE_LAST_RE.search(token.contents):
            errors.append(LintError(path, token.lineno, 'unsafe-output', '|safe output may not be used in <title>.'))
        if token.token_type != TokenType.TEXT:
            continue
        text, lowered, pos = token.contents, token.contents.lower(), 0
        while True:
            if not in_title:
                match = TITLE_OPEN_RE.search(text, pos)
                if not match:
                    break
                line = token.lineno + text.count('\n', 0, match.start())
                gt = text.find('>', match.end())
                if gt == -1 or depth:
                    return fail(line, '<title> must be complete and outside any {% if %}/{% for %} branch.')
                in_title, opened, pos = True, line, gt + 1
            else:
                close = lowered.find('</title', pos)
                segment = text[pos:] if close == -1 else text[pos:close]
                if '<' in segment:
                    return fail(token.lineno + text.count('\n', 0, pos), '<title> may hold plain text only.')
                if close == -1:
                    break
                if depth:
                    return fail(token.lineno + text.count('\n', 0, close),
                                '</title> must be outside any {% if %}/{% for %} branch.')
                in_title, pos = False, close + 7
    if in_title:
        fail(opened, '<title> is never closed.')


def _scan(path, text, pieces, errors, **options):
    scan = _MarkupScan(text, pieces, **options)
    scan.feed(text)
    scan.finish()
    errors.extend(LintError(path, line, rule, message) for line, rule, message in scan.found)


def _check_markup(path, source, tokens, errors):
    newlines = _newlines(source)
    for match in NONCE_RE.finditer(source):
        errors.append(LintError(path, _line_at(newlines, match.start()), 'inline-script',
                                'The CSP nonce is for platform scripts only.'))
    leading = True  # nothing but tags and whitespace so far: a DOCTYPE is still allowed
    for token in tokens:
        if token.token_type == TokenType.TEXT:
            if '<' in token.contents:
                _scan(path, token.contents, [(0, token.contents, token.lineno)], errors,
                      allow_doctype=leading, check_unclosed=False)
            leading = leading and not token.contents.strip()
        elif token.token_type == TokenType.VAR:
            leading = False
    _check_titles(path, tokens, errors)
    for fill in ('', ' ', None):
        text, pieces = _reconstruct(tokens, fill)
        _scan(path, text, pieces, errors)


def _check_lines(path, source, errors):
    """Guards the lexer: Django's tag regex is quadratic on an unclosed `{{`, so refuse those and huge lines first."""
    bad = False
    for number, line in enumerate(source.split('\n'), 1):
        if len(line) > MAX_LINE_LENGTH:
            bad = True
            errors.append(LintError(path, number, 'line-too-long', f'Lines may be at most {MAX_LINE_LENGTH} characters.'))
            continue
        pos = 0
        while (match := OPENER_RE.search(line, pos)):
            end = line.find(CLOSERS[match.group()], match.end())
            if end == -1:
                bad = True
                errors.append(LintError(path, number, 'unclosed-tag',
                                        f'{match.group()!r} is not closed on the same line.'))
                break
            pos = end + 2
    return bad


def _syntax_error(path, exc):
    token = getattr(exc, 'token', None)
    line = getattr(token, 'lineno', None) or (getattr(exc, 'template_debug', None) or {}).get('line') or 1
    if str(exc).startswith('Variables and attributes may not begin with underscores'):
        # Django's own parser refuses private names before the walk can see them: same rule, same outcome.
        return LintError(path, line, 'variable', f'Variable lookup is not allowed in store themes: {exc}')
    return LintError(path, line, 'syntax', f'Template syntax error: {exc}')


def _lint_template(path, data, own, errors):
    if len(data) > settings.THEME_STORE_MAX_TEMPLATE_BYTES:
        errors.append(LintError(path, 1, 'file-too-large',
                                f'Templates may be at most {settings.THEME_STORE_MAX_TEMPLATE_BYTES} bytes.'))
        return
    try:
        source = data.decode('utf-8')
    except UnicodeDecodeError:
        errors.append(LintError(path, 1, 'encoding', 'Templates must be UTF-8.'))
        return
    if _check_lines(path, source, errors):
        return
    try:
        tokens = DebugLexer(source).tokenize()
    except Exception:  # never raise on bad content
        errors.append(LintError(path, 1, 'syntax', 'Template could not be tokenised.'))
        return
    _check_markup(path, source, tokens, errors)
    if _check_tokens(path, tokens, errors):
        return  # compiling would only repeat the unknown library as a syntax error
    try:
        template = Template(source, engine=_lint_engine(frozenset(settings.THEME_STORE_ALLOWED_TAG_LIBRARIES)))
    except TemplateSyntaxError as exc:
        token = getattr(exc, 'token', None)
        bits = token.contents.split() if token is not None and token.token_type == TokenType.BLOCK else []
        if not (bits and bits[0] in FORBIDDEN_TAGS):  # already reported as forbidden-tag
            errors.append(_syntax_error(path, exc))
        return
    except Exception as exc:  # a tag library raising on odd input must not crash the upload
        errors.append(LintError(path, 1, 'syntax', f'Template could not be compiled: {type(exc).__name__}.'))
        return
    _check_nodes(path, template, own, errors)


def _lint_js(path, data, errors):
    source = data.decode('utf-8', errors='replace')
    newlines = _newlines(source)
    for match in JS_RE.finditer(source):
        label = re.sub(r'\s+', ' ', match.group()).split('(')[0].strip()
        errors.append(LintError(path, _line_at(newlines, match.start()), 'js-pattern', f'{label!r} is not allowed.'))


def validate_store_package(manifest, files):
    """Store-tier rules for a package. `files` maps archive paths (templates/..., static/...) to bytes. Returns every
    LintError found, ordered by path and line. Package structure rules (validate.py) are run separately."""
    errors = []
    tier = manifest.get('tier') if isinstance(manifest, dict) else getattr(manifest, 'tier', None)
    if tier != 'store':
        errors.append(LintError('theme.json', 1, 'manifest-tier', 'A store upload must declare "tier": "store".'))
    own = {name for name in files if name.startswith('templates/')}
    if sum(len(files[name]) for name in own) > settings.THEME_STORE_MAX_TEMPLATE_TOTAL_BYTES:
        errors.append(LintError('templates', 1, 'package-too-large',
                                f'Templates may total at most {settings.THEME_STORE_MAX_TEMPLATE_TOTAL_BYTES} bytes.'))
        return errors
    for path in sorted(files):
        if path.startswith('templates/') and path.rsplit('.', 1)[-1].lower() in ('html', 'txt'):
            _lint_template(path, files[path], own, errors)
        elif path.startswith('static/') and path.lower().endswith('.js'):
            _lint_js(path, files[path], errors)
    return sorted(set(errors), key=lambda e: (e.path, e.line, e.rule, e.message))
