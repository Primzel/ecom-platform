"""Rules every theme package must meet. A package is untrusted input until it passes all of them."""
import posixpath
import re
import stat

from django.conf import settings

from apps.themes.errors import PackageInvalid

TEMPLATE_EXTENSIONS = frozenset({'.html', '.txt'})
STATIC_EXTENSIONS = frozenset({'.css', '.js', '.map', '.png', '.jpg', '.jpeg', '.gif', '.svg', '.webp', '.ico',
                               '.woff', '.woff2', '.ttf', '.eot', '.less', '.scss'})
MANIFEST_NAME = 'theme.json'
# A single entry may expand at most this much. Small files are exempt: they legitimately compress well.
MAX_COMPRESSION_RATIO = 100
RATIO_CHECK_FROM_BYTES = 1024 * 1024
# Template tags a theme may never use, whatever libraries it loads: {% debug %} prints the whole context.
FORBIDDEN_TAGS = frozenset({'debug'})

LOAD_RE = re.compile(r'{%-?\s*load\s+(.*?)\s*-?%}', re.S)
TAG_RE = re.compile(r'{%-?\s*(\w+)')
SVG_EVENT_RE = re.compile(rb'\bon[a-z]+\s*=', re.I)


def check_path(name):
    """Reject absolute paths, backslashes, empty, '.' and '..' segments. Returns the path unchanged."""
    if not name or name.startswith('/') or '\\' in name or '\x00' in name:
        raise PackageInvalid(f'Unsafe path in package: {name!r}.')
    parts = name.rstrip('/').split('/')
    if any(part in ('', '.', '..') for part in parts):
        raise PackageInvalid(f'Unsafe path in package: {name!r}.')
    return name


def check_file_type(name):
    if name == MANIFEST_NAME:
        return
    top, _, rest = name.partition('/')
    ext = posixpath.splitext(name)[1].lower()
    if top == 'templates' and rest and ext in TEMPLATE_EXTENSIONS:
        return
    if top == 'static' and rest and ext in STATIC_EXTENSIONS:
        return
    raise PackageInvalid(f'File not allowed in a theme: {name!r}. Only theme.json, templates/ '
                         f'({", ".join(sorted(TEMPLATE_EXTENSIONS))}) and static/ files are allowed.')


def validate_entries(infos):
    """Check a package's zip entries (ZipInfo objects) before anything is extracted."""
    seen = set()
    files = 0
    total = 0
    for info in infos:
        name = check_path(info.filename)
        mode = info.external_attr >> 16
        if mode and stat.S_ISLNK(mode):
            raise PackageInvalid(f'Symbolic links are not allowed: {name!r}.')
        if info.is_dir():
            continue
        if name in seen:
            raise PackageInvalid(f'Duplicate entry in package: {name!r}.')
        seen.add(name)
        check_file_type(name)
        files += 1
        total += info.file_size
        if files > settings.THEME_MAX_FILES:
            raise PackageInvalid(f'A theme may hold at most {settings.THEME_MAX_FILES} files.')
        if total > settings.THEME_MAX_UNPACKED_BYTES:
            raise PackageInvalid(f'A theme may hold at most {settings.THEME_MAX_UNPACKED_BYTES} bytes unpacked.')
        if (info.file_size >= RATIO_CHECK_FROM_BYTES
                and info.file_size > MAX_COMPRESSION_RATIO * max(info.compress_size, 1)):
            raise PackageInvalid(f'Entry compresses suspiciously well: {name!r}.')
    if MANIFEST_NAME not in seen:
        raise PackageInvalid('The package has no theme.json.')


def loaded_libraries(source):
    """Tag libraries a template {% load %}s: `{% load a b %}` and `{% load x y from lib %}`."""
    libraries = set()
    for body in LOAD_RE.findall(source):
        tokens = body.split()
        if 'from' in tokens:
            index = tokens.index('from')
            libraries.update(tokens[index + 1:index + 2])
        else:
            libraries.update(tokens)
    return libraries


def validate_template_loads(manifest, templates):
    """Every library a template loads must be declared in theme.json (which parse_manifest already limited to the
    platform allow-list), and no template may use a forbidden tag. `templates` maps file names to source text."""
    declared = set(manifest.template_tags)
    for name, source in sorted(templates.items()):
        undeclared = sorted(loaded_libraries(source) - declared)
        if undeclared:
            raise PackageInvalid(f'{name} loads libraries not declared in theme.json: {", ".join(undeclared)}.')
        forbidden = sorted(set(TAG_RE.findall(source)) & FORBIDDEN_TAGS)
        if forbidden:
            raise PackageInvalid(f'{name} uses tags themes may not use: {", ".join(forbidden)}.')


def validate_svg(name, data):
    """SVGs can run script. Reject <script>, on* event attributes and javascript: URLs.

    LIMITS: this is a byte-substring check, not an XML parser. It does NOT catch a namespace-prefixed script element
    (`<x:script>`), an entity-encoded `java&#115;cript:` URL, or `<iframe srcdoc="&lt;script&gt;…">` inside a
    foreignObject (see the final review's probe). It is kept only for platform and partner packages, which are signed by
    the platform's own keys and so trusted code. Store-tier packages never contain SVG at all: the upload lint refuses
    them (rule `svg`), publish_assets refuses to publish one, and the preview asset view never serves one. Theme assets
    are also served with `Content-Security-Policy: sandbox; default-src 'none'` and nosniff (nginx, preview view)."""
    lowered = data.lower()
    if b'<script' in lowered or b'javascript:' in lowered or SVG_EVENT_RE.search(data):
        raise PackageInvalid(f'SVG contains script or event handlers: {name!r}.')
