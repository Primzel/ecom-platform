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
from django.core.signals import setting_changed
from django.dispatch import receiver
from django.template import Engine, TemplateSyntaxError
from django.template.backends.django import get_installed_libraries
from django.template.base import DebugLexer, Node, NodeList, Template, TokenType, VariableNode
from django.template.loader_tags import ExtendsNode as LoaderExtendsNode, IncludeNode
from django.utils.functional import Promise

from apps.themes.safe_template import is_denied_name, is_request_body, iter_filter_expressions, iter_variables

# Checked on lexer tokens, not nodes: Django 5.x no longer has {% ssi %}, so it never compiles to a node.
# querystring (Django 5.1+): reflects request.GET into the page and prints its values without the render guard.
FORBIDDEN_TAGS = frozenset({'debug', 'ssi', 'templatetag', 'querystring'})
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
# |safe is allowed only as the sole filter on one of these exact paths (or `description` of a loop variable over
# products/page_obj), never on a name rebound by with/as/firstof/cycle.
SAFE_PATHS = frozenset({('product', 'description'), ('category', 'description'), ('flatpage', 'content')})
SAFE_LOOP_SEQUENCES = frozenset({'products', 'page_obj'})
SAFE_VAR_RE = re.compile(r'\s*([A-Za-z_]\w*(?:\.\w+)*)\s*\|\s*safe\s*')
REFLECTED_FORM_PARTS = frozenset({'data', 'value', 'initial', 'cleaned_data'})
KWARG_RE = re.compile(r'(\w+)=')
# Names a trusted URL path relies on without a binding in the file: an include's `with` may not rebind them.
TRUSTED_URL_NAMES = frozenset({'homepage_url', 'thumb', 'footer'})
STRUCTURAL_TAGS = frozenset({'if', 'elif', 'else', 'endif', 'for', 'endfor', 'empty', 'with', 'endwith', 'block',
                             'endblock', 'load', 'extends', 'spaceless', 'endspaceless', 'autoescape',
                             'endautoescape', 'ifchanged', 'endifchanged', 'endblocktrans', 'endblocktranslate',
                             'plural'})
URL_TAGS = frozenset({'url', 'static', 'theme_static'})
URL_VAR_RE = re.compile(r"""^\s*([A-Za-z_][\w.]*)\s*(?:\|\s*(?:urlencode|iriencode)\s*(?::\s*(?:"[^"]*"|'[^']*'))?\s*)*$""")
URL_ATTRS = frozenset({'href', 'src', 'action', 'formaction', 'poster', 'data', 'xlink:href', 'srcset', 'ping'})
URL_LEAD_RE = re.compile(r'^[\x04-\x20\x7f]*')
URL_PREFIX_RE = re.compile(r'^(?:/|#|\?|https?://|mailto:|tel:)', re.I)
BOOLEAN_ATTRS = 'selected|checked|disabled|required|hidden|readonly|multiple|open'
_QUOTED = r"""(?:"[^"<>]*"|'[^'<>]*')"""
BOOLEAN_BRANCH_RE = re.compile(
    r"""(?:\s*(?:(?:%s)(?![\w-])(?:=%s)?|target=(["'])_blank\1"""
    r"""|rel=(["'])(?:noopener|noopener noreferrer|nofollow noopener noreferrer)\2))*\s*""" % (BOOLEAN_ATTRS, _QUOTED),
    re.I)
TITLE_OPEN_RE = re.compile(r'<title\b', re.I)
OPENER_RE = re.compile(r'\{[{%#]')
CLOSERS = {'{{': '}}', '{%': '%}', '{#': '#}'}
MAX_LINE_LENGTH = 8192
FORM_ACTION_ATTRS = frozenset({'action', 'formaction'})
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


def _check_script_blocks(path, tokens, errors):
    """A store template may not define a block the platform renders inside a <script> (THEME_STORE_SCRIPT_BLOCKS):
    its text would become script under the platform's CSP nonce."""
    for token in tokens:
        if token.token_type != TokenType.BLOCK:
            continue
        bits = token.contents.split()
        if len(bits) >= 2 and bits[0] == 'block' and bits[1] in settings.THEME_STORE_SCRIPT_BLOCKS:
            errors.append(LintError(path, token.lineno, 'script-block',
                                    f'{{% block {bits[1]} %}} is rendered inside a platform <script> and cannot be '
                                    'overridden. Put theme code in a static .js file.'))


def is_platform_template(name):
    """True for template names that a store-tier store always renders from the platform (payment templates)."""
    return _is_platform_template(name or '', tuple(settings.THEME_STORE_PLATFORM_TEMPLATES))


@lru_cache(maxsize=4096)
def _is_platform_template(name, patterns):
    # The loader asks for every template a store-tier page loads; the answer depends only on these arguments.
    clean = posixpath.normpath(name) if name else ''
    return any(_glob_match(clean, pattern) for pattern in patterns)


def _glob_match(name, pattern):
    """fnmatch per path segment: `*` never crosses a `/`. A final `**` segment matches one or more segments."""
    parts, pattern_parts = name.split('/'), pattern.split('/')
    if pattern_parts[-1] == '**':
        head = pattern_parts[:-1]
        return len(parts) > len(head) and all(fnmatchcase(a, b) for a, b in zip(parts, head))
    return len(parts) == len(pattern_parts) and all(fnmatchcase(a, b) for a, b in zip(parts, pattern_parts))


# The loader's answer per template name (store_tier_refuses), for the life of the process: a plain dict lookup on the
# render path. Cleared when any of the three settings it reads changes (tests).
_LOADER_REFUSALS = {}
_LOADER_REFUSALS_MAX = 4096
_LOADER_SETTINGS = frozenset({'THEME_STORE_PLATFORM_TEMPLATES', 'THEME_STORE_TEMPLATE_ALLOW',
                              'THEME_STORE_REFUSED_TEMPLATES'})


def store_tier_refuses(name):
    """True when a store-tier theme may not serve `name`: a payment template (is_platform_template) or a name outside
    the allow-list (is_store_template_allowed). Asked by the loader for every template a store-tier page loads."""
    verdict = _LOADER_REFUSALS.get(name)
    if verdict is None:
        verdict = is_platform_template(name) or not is_store_template_allowed(name)
        if isinstance(name, str) and len(_LOADER_REFUSALS) < _LOADER_REFUSALS_MAX:
            _LOADER_REFUSALS[name] = verdict
    return verdict


@receiver(setting_changed)
def _clear_loader_refusals(setting, **kwargs):
    if setting in _LOADER_SETTINGS:
        _LOADER_REFUSALS.clear()


def is_store_template_allowed(name):
    """True when a store-tier theme may ship (and the loader may serve) a template with this name: it matches
    THEME_STORE_TEMPLATE_ALLOW, matches none of THEME_STORE_REFUSED_TEMPLATES, and is a safe relative path.
    Payment templates are refused separately (is_platform_template)."""
    return _is_store_template_allowed(name or '', tuple(settings.THEME_STORE_TEMPLATE_ALLOW),
                                      tuple(settings.THEME_STORE_REFUSED_TEMPLATES))


@lru_cache(maxsize=4096)
def _is_store_template_allowed(name, allow, refused):
    # Asked by the loader for every template a store-tier page loads; depends only on these arguments.
    if not name or '\\' in name or '\x00' in name or name.startswith('/'):
        return False
    clean = posixpath.normpath(name)
    if clean != name.rstrip('/') or clean == '..' or clean.startswith('../'):
        return False  # '.', '..' or '//' segments: never a name a theme file can have
    if any(_glob_match(clean, pattern) for pattern in refused):
        return False
    return any(_glob_match(clean, pattern) for pattern in allow)


def _template_name(own, name):
    """(normalised name, refusal reason or None) for a literal include/extends target."""
    clean = posixpath.normpath(name) if name else ''
    if not name or '\\' in name or '\x00' in name or clean.startswith('/') or clean == '..' or clean.startswith('../') \
            or '/../' in f'/{name}/':
        return clean, 'is not a safe template path'
    if clean.startswith(ALWAYS_REFUSED_PREFIXES) or any(
            _glob_match(clean, pattern) for pattern in settings.THEME_STORE_REFUSED_TEMPLATES):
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
            and lookups):  # the path itself is judged on the token, with scope: _check_safe_tokens
        errors.append(LintError(path, line, 'unsafe-output',
                                '|safe is only allowed alone on {{ product.description }}, {{ category.description }}, '
                                '{{ flatpage.content }} or a description in a loop over products/page_obj.'))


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


def _check_nodes(path, template, own, errors, scope):
    nodes = template.nodelist.get_nodes_by_type(Node)
    shadowable = TRUSTED_URL_NAMES | scope.shadowable_names()
    skip = set()  # include/extends names: judged by include-target, not literal-markup
    for node in nodes:
        if isinstance(node, (IncludeNode, LoaderExtendsNode)):
            _check_target(path, node, own, errors, skip)
            if isinstance(node, IncludeNode):
                for name in sorted(shadowable & set(node.extra_context)):
                    errors.append(LintError(path, _node_line(node), 'dynamic-markup',
                                            f'{{% include %}} may not rebind {name!r} with `with`.'))
    for node, variables, filters in _owned_expressions(nodes):
        line = _node_line(node)
        for variable in variables:
            lookups = getattr(variable, 'lookups', None) or ()
            bad = next((part for part in lookups if is_denied_name(part)), None)
            if bad is None and any(is_request_body(None, part, i, lookups[0]) for i, part in enumerate(lookups)):
                bad = 'body'
            if bad is None and lookups and scope.form_like(lookups[0]) \
                    and any(part in REFLECTED_FORM_PARTS for part in lookups[1:]):
                bad = next(part for part in lookups[1:] if part in REFLECTED_FORM_PARTS)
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


class _ForLoop:
    """`untrusted`: an unpacking loop ({% for a, b in … %}: each name is a part of an item, not an item) or a loop that
    never renders (outside every block of a template that extends another). Its names never carry trust."""
    __slots__ = ('names', 'seq', 'node', 'untrusted')

    def __init__(self, names, seq, untrusted=False):
        self.names, self.seq, self.node, self.untrusted = names, seq, False, untrusted or len(names) != 1


class _Scope:
    """Which names a template rebinds, read from lexer tokens (so it works even where compilation fails). `bound` maps
    a name to the kinds of binding it has (url / thumb / menu / footer_menu from `... as name`, else other); a name
    bound by with/firstof/cycle/include-with or a keyword argument is also in `other`. For-loops are `_ForLoop`s."""

    AS_KINDS = {'url': 'url', 'oscar_thumbnail': 'thumb', 'menu_tree': 'menu', 'footer_menu_tree': 'footer_menu'}

    def __init__(self, tokens):
        self.other, self.bound = set(), {}
        self.entries = []
        self._loops_at = {}
        stack, in_comment = [], False
        # In a template that {% extends %} another, only its blocks render: a binding outside every block never runs,
        # so the name it seems to bind is really whatever the context holds. Such bindings count as `other`.
        extends, block_depth = False, 0
        for token in tokens:
            bits = []
            if token.token_type == TokenType.BLOCK:
                try:
                    bits = token.split_contents()
                except TemplateSyntaxError:
                    bits = token.contents.split()
            if in_comment:
                in_comment = not (bits and bits[0] == 'endcomment')
                continue
            if token.token_type == TokenType.VAR:
                self._loops_at[id(token)] = tuple(stack)
            if not bits:
                continue
            head = bits[0]
            inert = extends and block_depth == 0
            if head == 'extends':
                extends = True
            elif head == 'block':
                block_depth += 1
            elif head == 'endblock':
                block_depth = max(block_depth - 1, 0)
            if head == 'comment':
                in_comment = True
            elif head == 'for':
                loop = self._for_loop(bits, inert)
                self.entries.append(loop)
                stack.append(loop)
            elif head == 'endfor':
                if stack:
                    stack.pop()
            else:
                if len(bits) >= 3 and bits[-2] == 'as':
                    self._bind(bits[-1], 'other' if inert else self.AS_KINDS.get(head, 'other'))
                elif 'as' in bits[1:-1]:
                    # `{% cycle a b as name silent %}` and any other tag that binds a name before trailing flags: an
                    # untrusted rebinding, never one of the trusted `as` kinds.
                    self._bind(bits[len(bits) - 1 - bits[::-1].index('as') + 1], 'other')
                for match in map(KWARG_RE.match, bits[1:]):
                    if match:
                        self._bind(match.group(1), 'other')
        self.for_vars = {name for loop in self.entries for name in loop.names}
        roots = settings.THEME_STORE_CONTEXT_ROOTS
        self.roots = roots
        self.url_roots = {r for r in roots if r != 'request' and 'form' not in r.lower()}
        self.bad_rich = {n for e in self.entries if not self._rich(e) for n in e.names}
        self.bad_url = {n for e in self.entries if not self._url_loop(e) for n in e.names}
        self._trust_node_loops()
        self.form_vars = {n for e in self.entries if self.form_like(self._root(e.seq)) for n in e.names}

    def _bind(self, name, kind):
        self.bound.setdefault(name, set()).add(kind)
        if kind == 'other':
            self.other.add(name)

    @property
    def url_as(self):
        return {n for n, kinds in self.bound.items() if kinds == {'url'}}

    @property
    def thumb(self):
        return {n for n, kinds in self.bound.items() if kinds == {'thumb'}}

    def shadowable_names(self):
        """Names a trusted URL path may rely on: an include's `with` must not rebind them."""
        return {n for n, kinds in self.bound.items() if kinds & {'url', 'thumb', 'menu', 'footer_menu'}}

    @staticmethod
    def _for_loop(bits, inert=False):
        if 'in' not in bits:
            return _ForLoop([], '', True)
        i = bits.index('in')
        return _ForLoop(' '.join(bits[1:i]).replace(',', ' ').split(), bits[i + 1] if len(bits) > i + 1 else '',
                        inert)

    @staticmethod
    def _root(seq):
        match = re.match(r'\w+', seq)
        return match.group() if match else ''

    def form_like(self, name):
        return 'form' in name.lower() or name in getattr(self, 'form_vars', ())

    def _rich(self, entry):
        seq = entry.seq
        return (not entry.untrusted and seq in SAFE_LOOP_SEQUENCES and seq not in self.other
                and seq not in self.for_vars)

    def _url_loop(self, entry):
        root = self._root(entry.seq)
        return not entry.untrusted and root in self.url_roots and root not in self.other and root not in self.for_vars

    def _bound_only(self, name, kind):
        return self.bound.get(name) == {kind} and name not in self.for_vars

    def _trusted_node_names(self):
        bad = {n for e in self.entries if not e.node for n in e.names}
        return {n for e in self.entries if e.node for n in e.names} - bad - set(self.bound)

    def _node_sequence(self, seq, nodes):
        """Is `seq` a list of server-validated menu/social rows? (menu_tree / footer_menu_tree results, the rows,
        columns, links and children of those, and footer.social)"""
        base, *filters = seq.split('|')
        if not re.fullmatch(r'\w+(?:\.\w+)*', base) or any(f.split(':')[0] != 'menu_rows' for f in filters):
            return False
        parts = base.split('.')
        root = parts[0]
        if len(parts) == 1:
            return self._bound_only(root, 'menu') or root in nodes
        if len(parts) == 2 and not filters:
            if parts[1] in ('columns', 'links'):
                return self._bound_only(root, 'footer_menu')
            if parts[1] == 'children':
                return root in nodes
            if base == 'footer.social':
                return root in self.roots and root not in self.bound and root not in self.for_vars \
                    and root not in self.other
        return False

    def _trust_node_loops(self):
        changed = True
        while changed:  # trust only ever grows, so this ends
            changed = False
            nodes = self._trusted_node_names()
            for loop in self.entries:
                if not loop.node and not loop.untrusted and self._node_sequence(loop.seq, nodes):
                    loop.node, changed = True, True

    def _active(self, token, name, test):
        return any(name in e.names and test(e) for e in self._loops_at.get(id(token), ()))

    def node_url(self, name, token):
        return name in self._trusted_node_names() and name not in self.other \
            and self._active(token, name, lambda e: e.node)

    def safe_allowed(self, path, token):
        parts = tuple(path.split('.'))
        root = parts[0]
        if root in self.other or root in self.bad_rich:
            return False
        if parts in SAFE_PATHS:
            return True
        return len(parts) == 2 and parts[1] == 'description' and self._active(token, root, self._rich)

    def url_trusted(self, path, token):
        parts = path.split('.')
        root, last = parts[0], parts[-1]
        if any(part == 'request' or 'form' in part.lower() for part in parts) or root in self.other:
            return False
        if len(parts) == 2 and last == 'url':
            return (root in self.thumb and root not in self.for_vars) or self.node_url(root, token)
        if root in self.bad_url:
            return False
        if len(parts) == 1:
            return (root == 'homepage_url' and root in self.url_roots and root not in self.for_vars
                    and root not in self.bound) or (root in self.url_as and root not in self.for_vars)
        if last == 'get_absolute_url':
            return (root in self.url_roots and root not in self.for_vars) or self._active(token, root, self._url_loop)
        return False


def _marker(token, bits, scope):
    """Pass-3 stand-in for a tag or variable that produces output."""
    if token.token_type == TokenType.VAR:
        if SAFE_LAST_RE.search(token.contents):
            return MARKER_SAFE
        match = URL_VAR_RE.match(token.contents)
        return MARKER_URL if match and scope.url_trusted(match.group(1), token) else MARKER_BAD
    if bits and bits[0] in STRUCTURAL_TAGS:
        return MARKER_STRUCT
    if bits and bits[0] in URL_TAGS and bits[-2:-1] != ['as']:
        return MARKER_URL
    return MARKER_BAD


def _reconstruct(tokens, fill, scope):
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
        marker = _marker(token, bits, scope) if fill is None and kind in (TokenType.VAR, TokenType.BLOCK) else fill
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

    @staticmethod
    def _url_value_unsafe(value):
        body = URL_LEAD_RE.sub('', value)
        structural_first = body[:1] == MARKER_STRUCT
        body = body.lstrip(MARKER_STRUCT)
        if body[:1] == MARKER_URL:
            return body[1:].lstrip(MARKER_STRUCT + ' \t\n\r\f\v')[:1] in (MARKER_BAD, MARKER_SAFE)
        if body[:1] in (MARKER_BAD, MARKER_SAFE):
            return True
        return structural_first or not URL_PREFIX_RE.match(body)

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
            if name in URL_ATTRS and (MARKER_BAD in value or MARKER_URL in value or MARKER_SAFE in value):
                if self._url_value_unsafe(value):
                    self._add('dynamic-markup', f'{name}= must start with {{% url %}}, {{% static %}}, a trusted URL '
                              'variable, or a literal /, #, ?, http(s)://, mailto: or tel: outside any branch, and '
                              'trusted output may not be followed by other output.', line)
            if name.startswith('on'):
                self._add('inline-script', f'Inline event handler attribute {name!r} is not allowed.', line)
            if name == 'srcdoc':
                self._add('inline-script', 'srcdoc documents are not allowed.', line)
            if CONTROL_RE.sub('', value).lower().startswith(('javascript:', 'vbscript:')):
                self._add('inline-script', 'javascript: and vbscript: URLs are not allowed.', line)
            if name in FORM_ACTION_ATTRS and SCHEME_RE.match(CONTROL_RE.sub('', value).replace('\\', '/').lower()):
                self._add('form-action', f'{name}= must be relative (/, ?, #, {{% url %}} or empty): a form may not '
                          'post to another site.', line)
        if tag in FORBIDDEN_MARKUP_ELEMENTS:
            self._add('forbidden-markup', f'<{tag}> is not allowed in store themes.', line)
        if tag in FORBIDDEN_ELEMENTS:
            self._add('forbidden-element', f'<{tag}> is not allowed in store themes.', line)
        if tag == 'meta' and 'http-equiv' in values:  # refresh, content-security-policy, set-cookie, …
            self._add('forbidden-element', '<meta http-equiv> is not allowed in store themes.', line)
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


def _check_safe_tokens(path, tokens, scope, errors):
    for token in tokens:
        if token.token_type == TokenType.VAR and SAFE_LAST_RE.search(token.contents):
            match = SAFE_VAR_RE.fullmatch(token.contents)
            if not match or not scope.safe_allowed(match.group(1), token):
                errors.append(LintError(path, token.lineno, 'unsafe-output',
                                        '|safe is not allowed on this value (see the rules for rich-text output).'))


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
    scope = _Scope(tokens)
    _check_safe_tokens(path, tokens, scope, errors)
    for fill in ('', ' ', None):
        text, pieces = _reconstruct(tokens, fill, scope)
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
    _check_script_blocks(path, tokens, errors)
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
    _check_nodes(path, template, own, errors, _Scope(tokens))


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
    for path in sorted(own):
        if is_platform_template(path[len('templates/'):]):
            errors.append(LintError(path, 1, 'platform-template',
                                    'Payment templates are always rendered from the platform and cannot be replaced.'))
        elif not is_store_template_allowed(path[len('templates/'):]):
            errors.append(LintError(path, 1, 'template-path',
                                    'Store themes may only ship storefront templates (THEME_STORE_TEMPLATE_ALLOW) and '
                                    'templates in their own theme/, partials/ or layout/ folders. Staff, admin, '
                                    'error and email templates are always the platform\'s.'))
    for path in sorted(files):
        if path.startswith('static/') and path.lower().endswith('.svg'):
            errors.append(LintError(path, 1, 'svg', 'SVG files are not allowed in store themes (they can carry '
                                                    'script). Use PNG, JPEG, GIF or WebP images.'))
    for path in sorted(files):
        if path.startswith('templates/') and path.rsplit('.', 1)[-1].lower() in ('html', 'txt'):
            _lint_template(path, files[path], own, errors)
        elif path.startswith('static/') and path.lower().endswith('.js'):
            _lint_js(path, files[path], errors)
    return sorted(set(errors), key=lambda e: (e.path, e.line, e.rule, e.message))
