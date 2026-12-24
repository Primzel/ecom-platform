import io
import zipfile

from django.test import SimpleTestCase, override_settings

from apps.themes.errors import PackageInvalid
from apps.themes.manifest import parse_manifest
from apps.themes.tests.helpers import FIXTURE_THEME, make_zip
from apps.themes.validate import loaded_libraries, validate_entries, validate_svg, validate_template_loads


def infos(data):
    return zipfile.ZipFile(io.BytesIO(data)).infolist()


class EntryTests(SimpleTestCase):
    def test_valid_entries(self):
        validate_entries(infos(make_zip({'templates/a.html': b'x', 'static/css/a.css': b'x'})))

    def test_rejects(self):
        cases = {
            'traversal': {'templates/../../etc/x.html': b'x'},
            'absolute': {'/templates/a.html': b'x'},
            'backslash': {'templates\\a.html': b'x'},
            'python file': {'templates/a.py': b'x'},
            'outside content dirs': {'other/a.html': b'x'},
            'template type in static': {'static/a.exe': b'x'},
            'bare top dir file': {'templates': b'x'},
        }
        for label, entries in cases.items():
            with self.subTest(label), self.assertRaises(PackageInvalid):
                validate_entries(infos(make_zip(entries)))

    def test_rejects_missing_manifest(self):
        with self.assertRaises(PackageInvalid):
            validate_entries(infos(make_zip({'templates/a.html': b'x'}, manifest=False)))

    def test_rejects_symlink(self):
        buffer = io.BytesIO()
        with zipfile.ZipFile(buffer, 'w') as archive:
            archive.writestr('theme.json', b'{}')
            info = zipfile.ZipInfo('static/link.css')
            info.external_attr = 0o120777 << 16
            archive.writestr(info, '/etc/passwd')
        with self.assertRaises(PackageInvalid):
            validate_entries(infos(buffer.getvalue()))

    def test_rejects_duplicates(self):
        buffer = io.BytesIO()
        with zipfile.ZipFile(buffer, 'w') as archive:
            archive.writestr('theme.json', b'{}')
            archive.writestr('static/a.css', b'x')
            archive.writestr('static/a.css', b'y')
        with self.assertRaises(PackageInvalid):
            validate_entries(infos(buffer.getvalue()))

    @override_settings(THEME_MAX_FILES=2)
    def test_rejects_too_many_files(self):
        with self.assertRaises(PackageInvalid):
            validate_entries(infos(make_zip({'static/a.css': b'x', 'static/b.css': b'x'})))

    @override_settings(THEME_MAX_UNPACKED_BYTES=1000)
    def test_rejects_too_many_bytes(self):
        with self.assertRaises(PackageInvalid):
            validate_entries(infos(make_zip({'static/a.css': b'x' * 2000})))

    def test_rejects_compression_bomb(self):
        with self.assertRaises(PackageInvalid):
            validate_entries(infos(make_zip({'static/a.css': b'\0' * (5 * 1024 * 1024)})))


class TemplateLoadTests(SimpleTestCase):
    def setUp(self):
        self.manifest = parse_manifest((FIXTURE_THEME / 'theme.json').read_bytes())

    def test_loaded_libraries(self):
        source = '{% load i18n %}{% load a b %}{%- load x y from lib -%}'
        self.assertEqual(loaded_libraries(source), {'i18n', 'a', 'b', 'lib'})

    def test_declared_libraries_pass(self):
        validate_template_loads(self.manifest, {'templates/a.html': '{% load i18n theme_tags %}'})

    def test_undeclared_library_rejected(self):
        with self.assertRaises(PackageInvalid):
            validate_template_loads(self.manifest, {'templates/a.html': '{% load static %}'})

    def test_debug_tag_rejected(self):
        with self.assertRaises(PackageInvalid):
            validate_template_loads(self.manifest, {'templates/a.html': '{% debug %}'})


class SvgTests(SimpleTestCase):
    def test_clean_svg_passes(self):
        validate_svg('a.svg', (FIXTURE_THEME / 'static/img/acme-test.svg').read_bytes())

    def test_rejects(self):
        for data in (b'<svg><script>alert(1)</script></svg>', b'<svg onload="x()"></svg>',
                     b'<svg><a href="JavaScript:x()"/></svg>', b'<svg ONCLICK = "x"></svg>'):
            with self.subTest(data), self.assertRaises(PackageInvalid):
                validate_svg('a.svg', data)
