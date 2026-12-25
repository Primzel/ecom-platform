"""The store-tier CSP's static source is the real static base of the store's static storage (on S3: the bucket's
`<store>/static/` prefix), never the media prefix `<store>/`, and fails closed when that base is not a plain URL
prefix (SC-18, SI-10). All data is obviously fake (ACME-TEST); no network access."""
from types import SimpleNamespace
from unittest import mock

from django.core.exceptions import ImproperlyConfigured
from django.test import RequestFactory, SimpleTestCase, override_settings

from apps.dashboard.integrations import csp, zones
from apps.dashboard.integrations.tests.test_store_theme_csp import ENFORCE, NONCE, ORIGIN, StoreCspTestCase
from backends.storage_backends import MediaStorage
from backends.tests.test_storage_backends import AcmeTestStaticStorage, FakeTenantMixin

S3_STATIC = 'http://acme-test-bucket.invalid/ACME-TEST%20Store/static/'
S3_MEDIA = 'http://acme-test-bucket.invalid/ACME-TEST%20Store/'
PLAIN_DEFAULT = {'BACKEND': 'django.core.files.storage.FileSystemStorage'}


def static_storages(backend):
    return {'default': PLAIN_DEFAULT, 'staticfiles': {'BACKEND': backend}}


S3_STORAGES = static_storages('backends.tests.test_storage_backends.AcmeTestStaticStorage')
RAW_STORAGES = static_storages('apps.dashboard.integrations.tests.test_static_source.RawUrlStorage')


class RawUrlStorage(FakeTenantMixin, MediaStorage):
    """A storage that does not encode its URLs: what an unencoded tenant name would put in the header. Its key prefix
    is `<name>/static`, like StaticFileStorage."""
    raw_url = None

    @property
    def location(self):
        return '{}/static'.format(super().location)

    def url(self, name, parameters=None, expire=None, http_method=None):
        if self.raw_url is not None:
            return self.raw_url
        return 'http://acme-test-bucket.invalid/{}/static/{}'.format(self.tenant.name, name)


def tenant(name):
    return SimpleNamespace(name=name, s3_bucket_name='acme-test-bucket')


class StaticSourceTestCase(StoreCspTestCase):
    def setUp(self):
        super().setUp()
        csp._static_warned.clear()  # the dropped-source warning is logged once per store per process
        self.addCleanup(csp._static_warned.clear)


class S3StaticSourceTests(StaticSourceTestCase):
    def setUp(self):
        super().setUp()
        storages = override_settings(STORAGES=S3_STORAGES)
        storages.enable()
        self.addCleanup(storages.disable)

    def test_script_and_style_allow_the_static_prefix_not_the_site_or_media(self):
        for zone in (zones.GENERAL, zones.CHECKOUT, zones.PAYMENT):
            for user in (None, self.staff):
                with self.subTest(zone=zone, staff=user is not None):
                    d = self.store_policy(zone, user=user)
                    for directive in ('script-src', 'style-src', 'font-src'):
                        self.assertIn(S3_STATIC, d[directive], directive)
                        self.assertNotIn(S3_MEDIA, d[directive], directive)
                        self.assertNotIn(ORIGIN + '/static/', d[directive], directive)
                    self.assertEqual(d['script-src'][:2], [S3_STATIC, "'nonce-{}'".format(NONCE)])
                    self.assertNotIn("'self'", d['script-src'])
                    self.assertIn(S3_STATIC, d['img-src'])

    def test_an_encoded_semicolon_in_the_store_name_stays_inside_the_source(self):
        with mock.patch.object(AcmeTestStaticStorage, 'fake_tenant', tenant('ACME-TEST;script-src x')):
            d = self.store_policy()
        static = 'http://acme-test-bucket.invalid/ACME-TEST%3Bscript-src%20x/static/'
        self.assertIn(static, d['script-src'])
        self.assertEqual(list(d).count('script-src'), 1)

    def test_theme_assets_under_the_real_static_base_fail_the_policy(self):
        with override_settings(THEME_ASSET_URL=S3_STATIC + 'themes/'):
            with self.assertRaises(ImproperlyConfigured):
                self.store_policy()

    def test_theme_assets_on_the_site_do_not_overlap_the_bucket(self):
        self.assertIn(S3_STATIC, self.store_policy()['script-src'])  # default THEME_ASSET_URL: /theme-assets/

    def test_a_store_name_that_is_not_one_path_segment_drops_the_source(self):
        # "ACME-TEST Store/static" would make this store's static prefix another store's, and its media
        # (`ACME-TEST Store/static/partner_image/...`) would fall under that store's script-allowed prefix.
        for name in ('ACME-TEST Store/static', 'ACME-TEST\\Store', '..', '.'):
            csp._static_warned.clear()
            with self.subTest(name=name), mock.patch.object(AcmeTestStaticStorage, 'fake_tenant', tenant(name)), \
                    self.assertLogs('primzel.logger', 'WARNING') as logs:
                _, response = self.respond(version=self.live)
                self.assertNotIn('acme-test-bucket.invalid', response[ENFORCE])
                self.assertNotIn('ACME-TEST', '\n'.join(logs.output))


class FailClosedTests(StaticSourceTestCase):
    """A static base that is not a plain http(s) URL prefix is dropped (and logged without tenant data): a `;` would
    inject a directive, a quote or whitespace would add sources."""
    EXPECTED_DIRECTIVES = {'script-src', 'connect-src', 'frame-src', 'object-src', 'base-uri', 'default-src',
                           'style-src', 'img-src', 'font-src', 'frame-ancestors', 'report-uri', 'form-action'}

    def setUp(self):
        super().setUp()
        storages = override_settings(STORAGES=RAW_STORAGES)
        storages.enable()
        self.addCleanup(storages.disable)

    def assert_dropped(self, response, marker):
        header = response[ENFORCE]
        self.assertNotIn('acme-test-bucket.invalid', header)
        parts = [part.split()[0] for part in header.split('; ')]
        self.assertEqual(sorted(parts), sorted(self.EXPECTED_DIRECTIVES))
        self.assertNotIn(marker, header)

    def test_unsafe_store_names_drop_the_static_source(self):
        for name in ('ACME-TEST;script-src *', 'ACME-TEST,Store', "ACME-TEST'Store", 'ACME-TEST"Store',
                     'ACME-TEST Store', 'ACME-TEST\tStore', 'ACME-TEST\nStore', 'ACME-TEST\x00Store',
                     'ACME-TEST*Store', 'ACME-TEST%zzStore'):
            csp._static_warned.clear()
            with self.subTest(name=name), mock.patch.object(RawUrlStorage, 'fake_tenant', tenant(name)), \
                    self.assertLogs('primzel.logger', 'WARNING') as logs:
                _, response = self.respond(version=self.live)
                self.assert_dropped(response, 'Store')
                self.assertNotIn('ACME-TEST', '\n'.join(logs.output))

    def test_unsafe_urls_drop_the_static_source(self):
        for url in ('javascript://acme-test-bucket.invalid/static/csp-probe',
                    'ftp://acme-test-bucket.invalid/csp-probe',
                    'http://acme-test-bucket.invalid/static/csp-probe?X-Amz-Signature=acme-test',
                    'http://acme-test-bucket.invalid;/static/csp-probe', 'http:///static/csp-probe',
                    'http://user@acme-test-bucket.invalid/static/csp-probe'):
            csp._static_warned.clear()
            with self.subTest(url=url), mock.patch.object(RawUrlStorage, 'raw_url', url), \
                    self.assertLogs('primzel.logger', 'WARNING'):
                _, response = self.respond(version=self.live)
                self.assert_dropped(response, 'csp-probe')

    def test_a_path_that_is_not_bucket_plus_store_prefix_is_dropped(self):
        # The S3 path must be [/<bucket>]/<store>/static/: extra segments, or another store's prefix, are refused.
        for url in ('http://acme-test-bucket.invalid/acme-test/extra/ACME-TEST%20Store/static/csp-probe',
                    'http://acme-test-bucket.invalid/ACME-TEST%20Other/static/csp-probe',
                    'http://acme-test-bucket.invalid/ACME-TEST%20Store/csp-probe',
                    'http://acme-test-bucket.invalid/ACME-TEST%2FStore/static/csp-probe'):
            csp._static_warned.clear()
            with self.subTest(url=url), mock.patch.object(RawUrlStorage, 'raw_url', url), \
                    self.assertLogs('primzel.logger', 'WARNING'):
                _, response = self.respond(version=self.live)
                self.assert_dropped(response, 'csp-probe')

    def test_a_path_style_bucket_segment_is_allowed(self):
        url = 'http://acme-test-s3.invalid:4566/acme-test-bucket/ACME-TEST%20Store/static/csp-probe'
        with mock.patch.object(RawUrlStorage, 'raw_url', url):
            d = self.store_policy()
        self.assertIn('http://acme-test-s3.invalid:4566/acme-test-bucket/ACME-TEST%20Store/static/', d['script-src'])

    def test_the_warning_is_logged_once_per_store(self):
        with mock.patch.object(RawUrlStorage, 'fake_tenant', tenant('ACME-TEST;Store')), \
                self.assertLogs('primzel.logger', 'WARNING') as logs:
            for _ in range(3):
                self.respond(version=self.live)
        self.assertEqual(len(logs.records), 1)

    def test_the_nonce_and_platform_sources_remain(self):
        with mock.patch.object(RawUrlStorage, 'fake_tenant', tenant('ACME-TEST;Store')), \
                self.assertLogs('primzel.logger', 'WARNING'):
            d = self.store_policy()
        self.assertEqual(d['script-src'][0], "'nonce-{}'".format(NONCE))
        self.assertEqual(d['font-src'][:2], ["'self'", 'data:'])
        self.assertNotIn("'nonce-{}'".format(NONCE), d['font-src'])


class StaticSourceUnitTests(SimpleTestCase):
    def source(self, **settings):
        request = RequestFactory().get('/')
        with override_settings(**settings):
            return csp.static_source(request)

    def test_local_storages_use_static_url_on_this_site(self):
        for backend in ('django.contrib.staticfiles.storage.StaticFilesStorage',
                        'django.contrib.staticfiles.storage.ManifestStaticFilesStorage',
                        'django_tenants.staticfiles.storage.TenantStaticFilesStorage'):
            with self.subTest(backend=backend):
                self.assertEqual(self.source(STORAGES=static_storages(backend), STATIC_URL='/static/'),
                                 ORIGIN + '/static/')

    def test_an_absolute_static_url_is_read_from_the_storage_without_manifest_hashing(self):
        storages = static_storages('django.contrib.staticfiles.storage.ManifestStaticFilesStorage')
        self.assertEqual(self.source(STORAGES=storages, STATIC_URL='https://cdn.example.test/acme-test/'),
                         'https://cdn.example.test/acme-test/')

    def test_a_protocol_relative_static_url_takes_the_request_scheme(self):
        storages = static_storages('django.contrib.staticfiles.storage.StaticFilesStorage')
        self.assertEqual(self.source(STORAGES=storages, STATIC_URL='//cdn.example.test/acme-test/'),
                         'http://cdn.example.test/acme-test/')

    def test_the_s3_storage_gives_its_static_prefix(self):
        self.assertEqual(self.source(STORAGES=S3_STORAGES), S3_STATIC)


class AssetsOverlapStaticTests(SimpleTestCase):
    def test_compares_with_the_real_static_base_when_given(self):
        with override_settings(THEME_ASSET_URL=S3_STATIC + 'themes/', STATIC_URL='/static/'):
            self.assertTrue(csp.assets_overlap_static(static_base=S3_STATIC))
            self.assertFalse(csp.assets_overlap_static())  # STATIC_URL alone: the system check's view
        with override_settings(THEME_ASSET_URL='/theme-assets/', STATIC_URL='/static/'):
            self.assertFalse(csp.assets_overlap_static(static_base=S3_STATIC))
            self.assertTrue(csp.assets_overlap_static(static_base=ORIGIN + '/', origin=ORIGIN))

    def test_falls_back_to_static_url(self):
        with override_settings(THEME_ASSET_URL='/static/themes/', STATIC_URL='/static/'):
            self.assertTrue(csp.assets_overlap_static())
            self.assertTrue(csp.assets_overlap_static(static_base=None))
