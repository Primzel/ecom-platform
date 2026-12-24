import json

from django.test import SimpleTestCase

from apps.themes.errors import IncompatiblePlatform, ManifestInvalid
from apps.themes.manifest import check_platform, parse_manifest
from apps.themes.tests.helpers import FIXTURE_THEME


def manifest_with(**changes):
    data = json.loads((FIXTURE_THEME / 'theme.json').read_text())
    for key, value in changes.items():
        if value is ...:
            data.pop(key)
        else:
            data[key] = value
    return json.dumps(data)


class ParseManifestTests(SimpleTestCase):
    def test_fixture_parses(self):
        manifest = parse_manifest(manifest_with())
        self.assertEqual((manifest.name, manifest.version, manifest.tier), ('acme-test-theme', '1.0.0', 'platform'))
        self.assertEqual(manifest.template_tags, ('i18n', 'theme_tags'))

    def test_rejects(self):
        cases = {
            'bad json': '{',
            'not an object': '[]',
            'bad name': manifest_with(name='Acme Test'),
            'name too short': manifest_with(name='a'),
            'non-semver version': manifest_with(version='1.0'),
            'unknown tier': manifest_with(tier='merchant'),
            'parent set': manifest_with(parent='acme-test-base'),
            'library not allowed': manifest_with(template_tags=['i18n', 'acme_test_evil_tags']),
            'unknown schema': manifest_with(schema=2),
            'missing author': manifest_with(author=...),
            'unknown key': manifest_with(extra=True),
            'bad platform range': manifest_with(platform='latest'),
            'preview outside static': manifest_with(preview='templates/x.html'),
            'preview traversal': manifest_with(preview='static/../theme.json'),
        }
        for label, raw in cases.items():
            with self.subTest(label), self.assertRaises(ManifestInvalid):
                parse_manifest(raw)

    def test_dev_prerelease_version_is_allowed(self):
        self.assertEqual(parse_manifest(manifest_with(version='1.0.0-dev.3')).version, '1.0.0-dev.3')


class PlatformTests(SimpleTestCase):
    def test_range(self):
        manifest = parse_manifest(manifest_with(platform='>=0.1,<1'))
        check_platform(manifest, '0.1.1')
        with self.assertRaises(IncompatiblePlatform):
            check_platform(manifest, '1.0.0')

    def test_reads_version_file(self):
        check_platform(parse_manifest(manifest_with(platform='>=0')))
