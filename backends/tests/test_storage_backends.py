"""Per-store S3 storages: collected static files live under `<store>/static/`, apart from staff-uploaded media under
`<store>/`, so the store-tier CSP can allow the static prefix as a script source without admitting media (SC-18).
All data is obviously fake (ACME-TEST); no network access."""
from types import SimpleNamespace
from unittest import mock

from django.core.exceptions import ImproperlyConfigured
from django.test import SimpleTestCase
from storages.backends.s3boto3 import S3Boto3Storage

from backends.storage_backends import MediaStorage, StaticFileStorage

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
