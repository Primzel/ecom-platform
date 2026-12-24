"""Upload lint for store-tier theme packages: the first layer. Rejects unsafe content with line-numbered errors; the
render-time guard (apps.themes.safe_template) is the second layer and does not rely on this one.

Templates are only compiled, with the store tag libraries, never rendered. All data is untrusted: nothing here raises
on bad content.
"""
import posixpath
import re
from dataclasses import asdict, dataclass
from fnmatch import fnmatchcase
from functools import lru_cache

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
JS_PATTERNS = ('eval(', 'new Function(', 'document.cookie', 'importScripts(')

SCRIPT_RE = re.compile(r'<script\b[^>]*>(.*?)</script\s*>', re.I | re.S)
EVENT_ATTR_RE = re.compile(r'<[a-z][^>]*?\s(on[a-z]+\s*=)', re.I | re.S)
JS_URL_RE = re.compile(r'<[a-z][^>]*?(j\s*a\s*v\s*a\s*s\s*c\s*r\s*i\s*p\s*t\s*:)', re.I | re.S)
NONCE_RE = re.compile(r'csp_nonce')


@dataclass(frozen=True)
class LintError:
    path: str
    line: int
    rule: str
    message: str

    def as_dict(self):
        return asdict(self)


def _line_of(text, offset):
    return text.count('\n', 0, offset) + 1


@lru_cache(maxsize=8)
def _lint_engine(allowed):
    libraries = {name: path for name, path in get_installed_libraries().items() if name in allowed}
    return Engine(debug=True, libraries=libraries)


def _node_line(node):
    token = getattr(node, 'token', None)
    return getattr(token, 'lineno', None) or 1


def _check_tokens(path, source, errors):
    """{% load %} outside the store allow-list and forbidden tags. Reads lexer tokens, so tags inside comments or
    verbatim blocks are flagged too (conservative) but text that merely looks like a tag is not."""
    allowed = settings.THEME_STORE_ALLOWED_TAG_LIBRARIES
    found = False
    try:
        tokens = DebugLexer(source).tokenize()
    except Exception:  # never raise on bad content; compilation reports it
        return False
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
    if any(fnmatchcase(clean, pattern) for pattern in settings.THEME_STORE_PUBLIC_TEMPLATES):
        return clean, None
    return clean, 'is neither a template in this theme nor a public platform template'


def _check_target(path, node, own, errors):
    kind = 'include' if isinstance(node, IncludeNode) else 'extends'
    expression = node.template if isinstance(node, IncludeNode) else node.parent_name
    line = _node_line(node)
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


def _check_nodes(path, template, own, errors):
    nodes = template.nodelist.get_nodes_by_type(Node)
    for node in nodes:
        if isinstance(node, (IncludeNode, LoaderExtendsNode)):
            _check_target(path, node, own, errors)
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


def _check_text(path, source, errors):
    for match in SCRIPT_RE.finditer(source):
        if match.group(1).strip():
            errors.append(LintError(path, _line_of(source, match.start()), 'inline-script',
                                    'Inline <script> blocks are not allowed. Put the code in a static .js file.'))
    for match in EVENT_ATTR_RE.finditer(source):
        errors.append(LintError(path, _line_of(source, match.start(1)), 'inline-script',
                                'Inline event handler attributes (onclick=...) are not allowed.'))
    for match in JS_URL_RE.finditer(source):
        errors.append(LintError(path, _line_of(source, match.start(1)), 'inline-script',
                                'javascript: URLs are not allowed.'))
    for match in NONCE_RE.finditer(source):
        errors.append(LintError(path, _line_of(source, match.start()), 'inline-script',
                                'The CSP nonce is for platform scripts only.'))


def _syntax_error(path, exc):
    token = getattr(exc, 'token', None)
    line = getattr(token, 'lineno', None) or (getattr(exc, 'template_debug', None) or {}).get('line') or 1
    if str(exc).startswith('Variables and attributes may not begin with underscores'):
        # Django's own parser refuses private names before the walk can see them: same rule, same outcome.
        return LintError(path, line, 'variable', f'Variable lookup is not allowed in store themes: {exc}')
    return LintError(path, line, 'syntax', f'Template syntax error: {exc}')


def _lint_template(path, data, own, errors):
    try:
        source = data.decode('utf-8')
    except UnicodeDecodeError:
        errors.append(LintError(path, 1, 'encoding', 'Templates must be UTF-8.'))
        return
    _check_text(path, source, errors)
    if _check_tokens(path, source, errors):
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
    for pattern in JS_PATTERNS:
        start = 0
        while (index := source.find(pattern, start)) != -1:
            errors.append(LintError(path, _line_of(source, index), 'js-pattern', f'{pattern!r} is not allowed.'))
            start = index + len(pattern)


def validate_store_package(manifest, files):
    """Store-tier rules for a package. `files` maps archive paths (templates/..., static/...) to bytes. Returns every
    LintError found, ordered by path and line. Package structure rules (validate.py) are run separately."""
    errors = []
    own = {name for name in files if name.startswith('templates/')}
    for path in sorted(files):
        if path.startswith('templates/') and path.rsplit('.', 1)[-1].lower() in ('html', 'txt'):
            _lint_template(path, files[path], own, errors)
        elif path.startswith('static/') and path.lower().endswith('.js'):
            _lint_js(path, files[path], errors)
    return sorted(errors, key=lambda e: (e.path, e.line, e.rule))
