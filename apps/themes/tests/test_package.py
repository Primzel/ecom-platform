import json
import tempfile
from pathlib import Path

from django.test import SimpleTestCase

from apps.themes.errors import ManifestInvalid, PackageInvalid
from apps.themes.package import build_package, extract, read_package
from apps.themes.tests.helpers import FIXTURE_THEME, copy_fixture_theme


class BuildTests(SimpleTestCase):
    def test_reproducible(self):
        self.assertEqual(build_package(FIXTURE_THEME)[1], build_package(FIXTURE_THEME)[1])

    def test_entries_and_hidden_files_skipped(self):
        manifest, data = build_package(FIXTURE_THEME)
        _, archive = read_package(data)
        self.assertEqual(sorted(archive.namelist()), [
            'static/css/acme-test.css', 'static/img/acme-test.svg', 'templates/acme_test/hello.html', 'theme.json'])
        self.assertEqual(manifest.name, 'acme-test-theme')

    def test_version_override(self):
        manifest, data = build_package(FIXTURE_THEME, version_override='1.0.0-dev.2')
        self.assertEqual(manifest.version, '1.0.0-dev.2')
        self.assertEqual(read_package(data)[0].version, '1.0.0-dev.2')
        with self.assertRaises(ManifestInvalid):
            build_package(FIXTURE_THEME, version_override='latest')

    def test_disallowed_file_fails_the_build(self):
        theme = copy_fixture_theme()
        (theme / 'templates' / 'evil.py').write_text('import os')
        with self.assertRaises(PackageInvalid):
            build_package(theme)

    def test_undeclared_library_fails_the_build(self):
        theme = copy_fixture_theme()
        (theme / 'templates' / 'x.html').write_text('{% load static %}')
        with self.assertRaises(PackageInvalid):
            build_package(theme)

    def test_symlink_fails_the_build(self):
        theme = copy_fixture_theme()
        (theme / 'static' / 'link.css').symlink_to('/etc/hosts')
        with self.assertRaises(PackageInvalid):
            build_package(theme)

    def test_bad_manifest_json(self):
        theme = copy_fixture_theme()
        (theme / 'theme.json').write_text('{')
        with self.assertRaises(ManifestInvalid):
            build_package(theme)


class ReadTests(SimpleTestCase):
    def test_not_a_zip(self):
        with self.assertRaises(PackageInvalid):
            read_package(b'ACME-TEST not a zip')

    def test_extract(self):
        _, data = build_package(FIXTURE_THEME)
        _, archive = read_package(data)
        destination = Path(tempfile.mkdtemp(prefix='acme-test-'))
        extract(archive, destination)
        self.assertIn('ACME-TEST theme page', (destination / 'templates/acme_test/hello.html').read_text())
        self.assertEqual(json.loads((destination / 'theme.json').read_text())['name'], 'acme-test-theme')
