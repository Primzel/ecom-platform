"""Per-store S3 storages: collected static files live under `<store>/static/`, apart from staff-uploaded media under
`<store>/`, so the store-tier CSP can allow the static prefix as a script source without admitting media (SC-18).
All data is obviously fake (ACME-TEST); no network access."""
from types import SimpleNamespace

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
