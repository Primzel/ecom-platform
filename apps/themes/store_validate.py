"""Upload lint for store-tier theme packages: the first layer. Rejects unsafe content with line-numbered errors; the
render-time guard (apps.themes.safe_template) is the second layer and does not rely on this one.

Templates are only compiled, with the store tag libraries, never rendered. All data is untrusted: nothing here raises
on bad content.
"""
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
from django.template.base import DebugLexer, Node, NodeList, Template, TokenType
from django.template.loader_tags import ExtendsNode as LoaderExtendsNode, IncludeNode

from apps.themes.safe_template import is_denied_name, iter_filter_expressions, iter_variables

# Checked on lexer tokens, not nodes: Django 5.x no longer has {% ssi %}, so it never compiles to a node.
FORBIDDEN_TAGS = frozenset({'debug', 'ssi', 'templatetag'})
FORBIDDEN_FILTERS = frozenset({'pprint', 'stringformat'})
DICTSORT_FILTERS = frozenset({'dictsort', 'dictsortreversed'})
ALWAYS_REFUSED_PREFIXES = ('admin/', 'dashboard/', 'oscar/dashboard/')
# Linear, anchored patterns (no nested quantifiers).
JS_RE = re.compile(r'\beval\s*\(|\bnew\s+Function\s*\(|(?<![\w.])Function\s*\(|document\s*\.\s*cookie'
                   r'|\bimportScripts\s*\(')
NONCE_RE = re.compile(r'csp_nonce')
LITERAL_VAR_RE = re.compile(r"""^\s*(?:"((?:[^"\\]|\\.)*)"|'((?:[^'\\]|\\.)*)')\s*$""", re.S)
LITERAL_MARKUP_WORDS = ('script', 'javascript:', 'srcdoc')
SOURCE_ATTRS = {'script': 'src', 'iframe': 'src', 'object': 'data', 'embed': 'src', 'base': 'href'}
FORBIDDEN_ELEMENTS = frozenset({'base', 'object', 'embed'})
SCHEME_RE = re.compile(r'^(?:[a-z][a-z0-9+.\-]*:|//)')
CONTROL_RE = re.compile(r'[\x00-\x20\x7f]+')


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


def _static_like(node):
    func = getattr(node, 'func', None)
    return type(node).__name__ == 'StaticNode' or getattr(func, '__name__', '') == 'theme_static'


def _check_literals(path, line, node, expression, errors):
    """String literals (in {{ }}, filter and tag arguments) may not spell out markup: `{{ "<scr" }}ipt>`."""
    literals = [expression.var] if isinstance(expression.var, str) else []
    literals += [arg for _func, args in expression.filters for lookup, arg in args
                 if not lookup and isinstance(arg, str)]
    for value in literals:
        lowered = value.lower()
        words = () if _static_like(node) else LITERAL_MARKUP_WORDS  # asset paths may be named script.js
        if '<' in value or '>' in value or any(word in lowered for word in words):
            errors.append(LintError(path, line, 'literal-markup',
                                    'String literals may not contain markup or script keywords '
                                    '(<, >, script, javascript:, srcdoc).'))
            return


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
            if bad is not None:
                errors.append(LintError(path, line, 'variable',
                                        f'Variable lookup {bad!r} is not allowed in store themes.'))
        for expression in filters:
            _check_filter(path, line, expression, errors)
            if id(expression) not in skip:
                _check_literals(path, line, node, expression, errors)


def _reconstruct(tokens, fill):
    """The text the browser would see if every template tag rendered as `fill`: comments are dropped and a pure
    string-literal {{ }} is replaced by its value. Returns (text, pieces); pieces map offsets to source lines."""
    out, pieces, pos, in_comment = [], [], 0, False
    for token in tokens:
        kind, bits = token.token_type, None
        if kind == TokenType.BLOCK:
            bits = token.contents.split()
        if in_comment:
            in_comment = not (bits and bits[0] == 'endcomment')
            continue
        if kind == TokenType.TEXT:
            text = token.contents
        elif kind == TokenType.COMMENT:
            text = ''
        elif kind == TokenType.VAR:
            match = LITERAL_VAR_RE.match(token.contents)
            text = re.sub(r'\\(.)', r'\1', match.group(1) if match.group(1) is not None else match.group(2)) \
                if match else fill
        else:
            in_comment = bool(bits and bits[0] == 'comment')
            text = '' if in_comment else fill
        if text:
            pieces.append((pos, text, token.lineno))
            out.append(text)
            pos += len(text)
    return ''.join(out), pieces


class _MarkupScan(HTMLParser):
    """One tag-aware pass over reconstructed HTML. Collects (line, rule, message) findings."""

    def __init__(self, text, pieces):
        super().__init__(convert_charrefs=True)
        self.found = []
        self._pieces = pieces
        self._starts = [start for start, _text, _line in pieces]
        self._rows = [0] + [i + 1 for i, ch in enumerate(text) if ch == '\n']
        self._script_line = None

    def _line(self):
        row, col = self.getpos()
        offset = self._rows[min(row, len(self._rows)) - 1] + col
        index = bisect_right(self._starts, offset) - 1
        if index < 0:
            return 1
        start, text, line = self._pieces[index]
        return line + text.count('\n', 0, offset - start)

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
        if self._script_line is not None and data.strip():
            self._add('inline-script', 'Inline <script> blocks are not allowed. Put the code in a static .js file.',
                      self._script_line)

    def finish(self):
        self.close()
        if self._script_line is not None:
            self._add('inline-script', '<script> has no closing tag.', self._script_line)

    def _tag(self, tag, attrs, self_closing):
        line = self._line()
        values = {}
        for name, value in attrs:
            value = value or ''
            values[name] = value
            if name.startswith('on'):
                self._add('inline-script', f'Inline event handler attribute {name!r} is not allowed.', line)
            if name == 'srcdoc':
                self._add('inline-script', 'srcdoc documents are not allowed.', line)
            if CONTROL_RE.sub('', value).lower().startswith(('javascript:', 'vbscript:')):
                self._add('inline-script', 'javascript: and vbscript: URLs are not allowed.', line)
        if tag in FORBIDDEN_ELEMENTS:
            self._add('forbidden-element', f'<{tag}> is not allowed in store themes.', line)
        if tag == 'meta' and CONTROL_RE.sub('', values.get('http-equiv', '')).lower() == 'refresh':
            self._add('forbidden-element', '<meta http-equiv="refresh"> is not allowed in store themes.', line)
        if tag in ('script', 'iframe'):
            source = CONTROL_RE.sub('', values.get(SOURCE_ATTRS[tag], '')).lower()
            if SCHEME_RE.match(source):
                self._add('external-source', f'<{tag}> may only load files from the theme or the platform.', line)
        if tag == 'script':
            if self_closing:
                self._add('inline-script', '<script> has no closing tag.', line)
            else:
                self._script_line = line


def _check_markup(path, source, tokens, errors):
    newlines = _newlines(source)
    for match in NONCE_RE.finditer(source):
        errors.append(LintError(path, _line_at(newlines, match.start()), 'inline-script',
                                'The CSP nonce is for platform scripts only.'))
    for fill in ('', ' '):
        text, pieces = _reconstruct(tokens, fill)
        scan = _MarkupScan(text, pieces)
        scan.feed(text)
        scan.finish()
        errors.extend(LintError(path, line, rule, message) for line, rule, message in scan.found)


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
    for path in sorted(files):
        if path.startswith('templates/') and path.rsplit('.', 1)[-1].lower() in ('html', 'txt'):
            _lint_template(path, files[path], own, errors)
        elif path.startswith('static/') and path.lower().endswith('.js'):
            _lint_js(path, files[path], errors)
    return sorted(set(errors), key=lambda e: (e.path, e.line, e.rule, e.message))
