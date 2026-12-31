"""Per-store S3 storages: collected static files live under `<store>/static/`, apart from staff-uploaded media under
`<store>/`, so the store-tier CSP can allow the static prefix as a script source without admitting media (SC-18).
All data is obviously fake (ACME-TEST); no network access."""
import json
import os
import shutil
import tempfile
from types import SimpleNamespace
from unittest import mock

from django.core.exceptions import ImproperlyConfigured
from django.db import connection
from django.test import SimpleTestCase
from storages.backends.s3boto3 import S3Boto3Storage

from backends.storage_backends import MediaStorage, StaticFileStorage, TenantManifestStaticFilesStorage

FAKE_TENANT = SimpleNamespace(name='ACME-TEST Store', s3_bucket_name='acme-test-bucket')


class FakeTenantMixin:
    """The tenant without a database lookup, a custom domain so url() needs no AWS call, and no manifest read."""
    custom_domain = 'acme-test-bucket.invalid'
    url_protocol = 'http:'
    fake_tenant = FAKE_TENANT

    @property
    def tenant(self):
        return self.fake_tenant

    def read_manifest(self):
        return None


class AcmeTestMediaStorage(FakeTenantMixin, MediaStorage):
    pass


class AcmeTestStaticStorage(FakeTenantMixin, StaticFileStorage):
    pass


class StorageLocationTests(SimpleTestCase):
    def test_media_stays_at_the_store_root(self):
        self.assertEqual(AcmeTestMediaStorage().location, 'ACME-TEST Store')

    def test_static_lives_under_the_store_static_folder(self):
        self.assertEqual(AcmeTestStaticStorage().location, 'ACME-TEST Store/static')

    def test_static_urls_are_under_static_and_media_urls_are_not(self):
        # The storage's own URL, before ManifestFilesMixin's hashing (no manifest here).
        self.assertEqual(S3Boto3Storage.url(AcmeTestStaticStorage(), 'oscar/css/styles.css'),
                         'http://acme-test-bucket.invalid/ACME-TEST%20Store/static/oscar/css/styles.css')
        self.assertEqual(AcmeTestMediaStorage().url('images/acme-test.png'),
                         'http://acme-test-bucket.invalid/ACME-TEST%20Store/images/acme-test.png')


UNSAFE_NAMES = ('ACME-TEST Store/static', 'ACME-TEST/Store', '/ACME-TEST', 'ACME-TEST\\Store', '.', '..', '')


class UnsafeStoreNameTests(SimpleTestCase):
    """A store name that is not one path segment could put one store's media inside another store's static folder
    (`ACME-TEST Store/static` + media key = under store `ACME-TEST Store`'s script-allowed prefix): refused."""

    def test_media_and_static_refuse_a_name_that_is_not_one_path_segment(self):
        for name in UNSAFE_NAMES:
            for storage_class in (AcmeTestMediaStorage, AcmeTestStaticStorage):
                storage = storage_class()  # one shared instance, built under another store (as storages[] does)
                with self.subTest(name=name, storage=storage_class.__name__), \
                        mock.patch.object(storage_class, 'fake_tenant', SimpleNamespace(name=name,
                                                                                       s3_bucket_name='acme-test')):
                    with self.assertRaises(ImproperlyConfigured):
                        storage.location
                    with self.assertRaises(ImproperlyConfigured):
                        S3Boto3Storage.url(storage, 'partner_image/acme-test.png')

    def test_ordinary_names_with_dots_and_spaces_are_kept(self):
        for name in ('ACME-TEST Store', 'ACME-TEST.Store', 'ACME-TEST ... Store', '.ACME-TEST'):
            with self.subTest(name=name), mock.patch.object(AcmeTestMediaStorage, 'fake_tenant',
                                                            SimpleNamespace(name=name, s3_bucket_name='acme-test')):
                self.assertEqual(AcmeTestMediaStorage().location, name)


class TenantManifestStaticFilesStorageTests(SimpleTestCase):
    """Filesystem static storage with content-hashed names (production without S3). One storage serves every store, so
    each store's own manifest, in its own folder, decides its URLs. All names are fake (acme_test_*)."""

    def setUp(self):
        self.previous_schema = connection.schema_name
        self.root = tempfile.mkdtemp(prefix='acme-test-static-')
        self.addCleanup(shutil.rmtree, self.root, True)
        self.addCleanup(connection.set_schema, self.previous_schema)
        settings_override = self.settings(
            DEBUG=False, STATIC_ROOT=self.root, STATIC_URL='/static/', MULTITENANT_RELATIVE_STATIC_ROOT='%s',
            REWRITE_STATIC_URLS=True)
        settings_override.enable()
        self.addCleanup(settings_override.disable)

    def use_schema(self, schema):
        connection.set_schema(schema)

    def write(self, schema, name, content=b'acme-test'):
        path = os.path.join(self.root, schema, name)
        os.makedirs(os.path.dirname(path), exist_ok=True)
        with open(path, 'wb') as f:
            f.write(content)

    def write_manifest(self, schema, paths):
        self.write(schema, 'staticfiles.json', json.dumps({'version': '1.1', 'paths': paths, 'hash': ''}).encode())

    def storage(self):
        return TenantManifestStaticFilesStorage()

    def test_each_store_uses_its_own_manifest(self):
        self.write_manifest('acme_test_a', {'app/acme.js': 'app/acme.aaaaaaaaaaaa.js'})
        self.write_manifest('acme_test_b', {'app/acme.js': 'app/acme.bbbbbbbbbbbb.js'})
        storage = self.storage()  # one shared instance, as storages['staticfiles'] is
        self.use_schema('acme_test_a')
        self.assertEqual(storage.url('app/acme.js'), '/static/acme_test_a/app/acme.aaaaaaaaaaaa.js')
        self.use_schema('acme_test_b')
        self.assertEqual(storage.url('app/acme.js'), '/static/acme_test_b/app/acme.bbbbbbbbbbbb.js')
        self.use_schema('acme_test_a')
        self.assertEqual(storage.url('app/acme.js'), '/static/acme_test_a/app/acme.aaaaaaaaaaaa.js')

    def test_a_file_missing_everywhere_keeps_its_plain_name_instead_of_failing_the_page(self):
        self.write_manifest('acme_test_a', {'app/acme.js': 'app/acme.aaaaaaaaaaaa.js'})
        self.use_schema('acme_test_a')
        with self.assertLogs('primzel.logger', 'WARNING'):
            self.assertEqual(self.storage().url('app/missing.js'), '/static/acme_test_a/app/missing.js')

    def test_a_store_without_a_manifest_yet_is_read_again_later(self):
        self.write('acme_test_new', 'app/acme.js')
        self.use_schema('acme_test_new')
        storage = self.storage()
        with mock.patch('backends.storage_backends.time.monotonic', return_value=1000.0):
            # No manifest: the name is hashed from the file on disk.
            self.assertRegex(storage.url('app/acme.js'), r'^/static/acme_test_new/app/acme\.[0-9a-f]{12}\.js$')
        self.write_manifest('acme_test_new', {'app/acme.js': 'app/acme.cccccccccccc.js'})
        with mock.patch('backends.storage_backends.time.monotonic', return_value=1000.0 + 61):
            self.assertEqual(storage.url('app/acme.js'), '/static/acme_test_new/app/acme.cccccccccccc.js')

    def test_collecting_writes_hashed_files_and_the_manifest_into_the_store_folder(self):
        self.use_schema('acme_test_a')
        storage = self.storage()
        self.write('acme_test_a', 'app/acme.css', b'body { background: url("acme.png"); }')
        self.write('acme_test_a', 'app/acme.png', b'acme-test-png')
        paths = {name: (storage, name) for name in ('app/acme.css', 'app/acme.png')}
        for _name, _hashed, processed in storage.post_process(paths):
            self.assertNotIsInstance(processed, Exception)
        with open(os.path.join(self.root, 'acme_test_a', 'staticfiles.json')) as f:
            manifest = json.load(f)['paths']
        self.assertRegex(manifest['app/acme.css'], r'^app/acme\.[0-9a-f]{12}\.css$')
        self.assertTrue(os.path.exists(os.path.join(self.root, 'acme_test_a', manifest['app/acme.css'])))
        self.assertFalse(os.path.exists(os.path.join(self.root, 'acme_test_b')))
        self.assertEqual(storage.url('app/acme.css'), '/static/acme_test_a/' + manifest['app/acme.css'])
        # A fresh process (a gunicorn worker) reads the same manifest.
        self.assertEqual(self.storage().url('app/acme.css'), '/static/acme_test_a/' + manifest['app/acme.css'])
