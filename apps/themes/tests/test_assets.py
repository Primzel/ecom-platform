import tempfile
import uuid
from pathlib import Path

from django.core.exceptions import ImproperlyConfigured
from django.test import SimpleTestCase, override_settings

from apps.themes.assets import CacheAssetTarget, get_asset_target, theme_asset_url
from apps.themes.assets.filesystem import FileSystemAssetTarget
from apps.themes.assets.s3 import S3AssetTarget
from apps.themes.tests.helpers import FIXTURE_THEME
from apps.themes.tests.test_store import localstack_endpoint

STATIC = FIXTURE_THEME / 'static'


class FileSystemTargetTests(SimpleTestCase):
    def test_publish_once(self):
        root = Path(tempfile.mkdtemp(prefix='acme-test-assets-'))
        target = FileSystemAssetTarget(root)
        target.publish('acme-test-theme', '1.0.0', STATIC)
        published = root / 'acme-test-theme' / '1.0.0' / 'css' / 'acme-test.css'
        self.assertEqual(published.read_text(), (STATIC / 'css' / 'acme-test.css').read_text())
        published.write_text('changed')
        target.publish('acme-test-theme', '1.0.0', STATIC)  # never overwrites a published version
        self.assertEqual(published.read_text(), 'changed')


class S3TargetTests(SimpleTestCase):
    def test_publish_with_cache_headers(self):
        endpoint = localstack_endpoint()
        if not endpoint:
            self.skipTest('LocalStack is not reachable')
        bucket = f'acme-test-assets-{uuid.uuid4().hex[:12]}'
        target = S3AssetTarget(bucket, 'theme-assets', endpoint)
        region = target.client.meta.region_name
        target.client.create_bucket(Bucket=bucket, **({'CreateBucketConfiguration': {'LocationConstraint': region}}
                                                      if region not in (None, 'us-east-1') else {}))
        target.publish('acme-test-theme', '1.0.0', STATIC)
        head = target.client.head_object(Bucket=bucket, Key='theme-assets/acme-test-theme/1.0.0/css/acme-test.css')
        self.assertEqual(head['CacheControl'], 'public, max-age=31536000, immutable')
        self.assertEqual(head['ContentType'], 'text/css')
        self.assertTrue(target.is_published('acme-test-theme', '1.0.0'))


class UrlTests(SimpleTestCase):
    @override_settings(THEME_ASSET_URL='/theme-assets/')
    def test_url(self):
        self.assertEqual(theme_asset_url('eggs', '1.0.0', 'css/a b.css'), '/theme-assets/eggs/1.0.0/css/a%20b.css')

    @override_settings(THEME_ASSET_URL='https://cdn.example.test/theme-assets')
    def test_cdn_url(self):
        self.assertEqual(theme_asset_url('eggs', '1.0.0', 'js/app.js'),
                         'https://cdn.example.test/theme-assets/eggs/1.0.0/js/app.js')

    def test_rejects_traversal(self):
        for path in ('../theme.json', '/etc/passwd', 'css/../../x', 'a\\b', ''):
            with self.subTest(path), self.assertRaises(ValueError):
                theme_asset_url('eggs', '1.0.0', path)


class GetTargetTests(SimpleTestCase):
    def test_targets(self):
        self.assertIsInstance(get_asset_target('cache'), CacheAssetTarget)
        self.assertIsInstance(get_asset_target('file:///var/www/theme-assets'), FileSystemAssetTarget)
        self.assertIsInstance(get_asset_target('s3://acme-test-bucket/theme-assets'), S3AssetTarget)
        with self.assertRaises(ImproperlyConfigured):
            get_asset_target('http://example.test')
