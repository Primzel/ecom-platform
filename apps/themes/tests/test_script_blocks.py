"""Platform inline scripts carry the CSP nonce, so a store template must never be able to put text inside one (SC-18).

- Every `{% block %}` that sits inside a `<script>` element in a platform template a store theme can extend (the
  THEME_STORE_PUBLIC_TEMPLATES and the chain they extend) is listed in THEME_STORE_SCRIPT_BLOCKS: the upload lint
  refuses store templates that define one (rule `script-block`), and the platform renders them with {% scriptblock %},
  which ignores store-tier overrides.
- A nonced platform script holds no `{% block %}` or `{% include %}`: only {% scriptblock %} for overridable bodies.
- Every inline platform storefront script carries the nonce.
All data is obviously fake (ACME-TEST)."""
import glob
import os
import re

from django.conf import settings
from django.template import TemplateDoesNotExist, engines
from django.template.base import Lexer, TokenType
from django.test import SimpleTestCase

from apps.themes.loader import ThemeTemplateLoader
from apps.themes.store_validate import _glob_match

EXTENDS_RE = re.compile(r'{%\s*extends\s+["\']([^"\']+)["\']\s*%}')
SCRIPT_RE = re.compile(r'<script\b([^>]*)>(.*?)</script', re.I | re.S)
MARKER_RE = re.compile(r'\x01(\d+)\x01')


def platform_loaders():
    return [loader for loader in engines['django'].engine.template_loaders
            if not isinstance(loader, ThemeTemplateLoader)]


def find(name, skip=()):
    for loader in platform_loaders():
        for origin in loader.get_template_sources(name):
            if origin in skip:
                continue
            try:
                return origin, loader.get_contents(origin)
            except TemplateDoesNotExist:
                continue
    return None, None


def chain(name):
    """[(origin, source)] for `name` and every platform template it extends (literal names)."""
    seen, out = [], []
    while name:
        origin, source = find(name, seen)
        if origin is None:
            break
        seen.append(origin)
        out.append((origin, source))
        match = EXTENDS_RE.search(source)
        name = match.group(1) if match else None
    return out


def public_names():
    names = set()
    for loader in platform_loaders():
        for directory in loader.get_dirs():
            for pattern in settings.THEME_STORE_PUBLIC_TEMPLATES:
                for path in glob.glob(os.path.join(str(directory), pattern)):
                    name = os.path.relpath(path, str(directory)).replace(os.sep, '/')
                    if _glob_match(name, pattern):
                        names.add(name)
    return sorted(names)


def scripts(source):
    """[(opening-tag tokens, body tokens)] of every <script> element, template tags as BLOCK token contents."""
    tokens = Lexer(source).tokenize()
    text, blocks = [], []
    for token in tokens:
        if token.token_type == TokenType.TEXT:
            text.append(token.contents)
        elif token.token_type == TokenType.BLOCK:
            blocks.append(token.contents.split())
            text.append('\x01{}\x01'.format(len(blocks) - 1))
        elif token.token_type == TokenType.VAR:
            text.append('V')
    out = []
    for match in SCRIPT_RE.finditer(''.join(text)):
        attrs = [blocks[int(i)] for i in MARKER_RE.findall(match.group(1))]
        body = [blocks[int(i)] for i in MARKER_RE.findall(match.group(2))]
        out.append((match.group(1), attrs, body))
    return out


def storefront_project_templates():
    root = os.path.join(str(settings.BASE_DIR), 'templates')
    for path in sorted(glob.glob(os.path.join(root, '**', '*.html'), recursive=True)):
        name = os.path.relpath(path, root).replace(os.sep, '/')
        if name.startswith(('admin/', 'oscar/dashboard/', 'dashboard/')):
            continue
        with open(path, encoding='utf-8') as handle:
            yield name, handle.read()


def nonced(attrs, attr_tags):
    return any(bits[:1] == ['csp_nonce'] for bits in attr_tags)


class ScriptBlockTests(SimpleTestCase):
    def test_public_chain_script_blocks_are_all_listed(self):
        found, includes = {}, []
        for name in public_names():
            for origin, source in chain(name):
                for _attrs, _attr_tags, body in scripts(source):
                    for bits in body:
                        if bits[:1] in (['block'], ['scriptblock']):
                            found.setdefault(bits[1], set()).add(origin.template_name)
                        if bits[:1] in (['include'], ['extends']):
                            includes.append((origin.name, bits))
        self.assertIn('onbodyload', found)
        self.assertIn('extratracking', found)
        missing = {block: names for block, names in found.items() if block not in settings.THEME_STORE_SCRIPT_BLOCKS}
        self.assertEqual(missing, {}, 'add these blocks to THEME_STORE_SCRIPT_BLOCKS')
        self.assertEqual(includes, [])

    def test_nonced_platform_scripts_hold_no_overridable_content(self):
        checked = 0
        for name, source in storefront_project_templates():
            for attrs, attr_tags, body in scripts(source):
                if not nonced(attrs, attr_tags):
                    continue
                checked += 1
                for bits in body:
                    self.assertNotIn(bits[0], ('block', 'include', 'extends'), (name, bits))
                    if bits[0] == 'scriptblock':
                        self.assertIn(bits[1], settings.THEME_STORE_SCRIPT_BLOCKS, name)
        self.assertGreaterEqual(checked, 5)  # base (2), stripe, paypal, preview

    def test_every_inline_storefront_script_is_nonced(self):
        missing = []
        for name, source in storefront_project_templates():
            for attrs, attr_tags, _body in scripts(source):
                if 'src=' not in attrs and not nonced(attrs, attr_tags):
                    missing.append(name)
        self.assertEqual(missing, [])

    def test_script_block_tags_are_not_available_to_store_themes(self):
        self.assertNotIn('integrations_tags', settings.THEME_STORE_ALLOWED_TAG_LIBRARIES)
