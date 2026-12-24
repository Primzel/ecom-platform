import datetime
from django.db import IntegrityError, transaction
from django_tenants.utils import schema_context

from apps.dashboard.configurable_menu.tests.utils import TenantTestCase
from multitenancy.models import Tenant
from apps.themes.manifest import NAME_RE
from apps.themes.models import Theme, ThemeUploadJob, ThemeVersion, store_theme_name


def make_other_tenant():
    other = Tenant(schema_name='acme_test_other_store', name='ACME-TEST Other', paid_until=datetime.date(2099, 1, 1),
                   on_trial=False)
    other.auto_create_schema = False
    with schema_context('public'):
        other.save()
    return other


def make_store_theme(tenant, name):
    return Theme.objects.create(name=name, display_name='ACME-TEST', tier=Theme.TIER_STORE, owner_tenant=tenant)


class StoreConstraintTests(TenantTestCase):
    def test_store_theme_requires_owner(self):
        with self.assertRaises(IntegrityError), transaction.atomic():
            Theme.objects.create(name='acme-test-nowner', display_name='ACME-TEST', tier=Theme.TIER_STORE)

    def test_platform_theme_rejects_owner(self):
        with self.assertRaises(IntegrityError), transaction.atomic():
            Theme.objects.create(name='acme-test-owned', display_name='ACME-TEST', tier=Theme.TIER_PLATFORM,
                                 owner_tenant=self.tenant)

    def test_store_theme_with_owner_is_valid(self):
        theme = make_store_theme(self.tenant, 'acme-test-valid')
        self.assertEqual(theme.owner_tenant_id, self.tenant.pk)

    def test_pre_existing_rows_keep_status_and_get_defaults(self):
        theme = Theme.objects.create(name='acme-test-old', display_name='ACME-TEST', tier=Theme.TIER_PLATFORM)
        version = ThemeVersion.objects.create(theme=theme, version='1.0.0', manifest={}, sha256='0' * 64,
                                              key_id='acme-test-key-1', status=ThemeVersion.STATUS_APPROVED)
        version.refresh_from_db()
        self.assertEqual(version.status, 'approved')
        self.assertIsNone(version.submitted_at)
        self.assertIsNone(version.uploaded_by_id)
        self.assertEqual(version.review_report, {})
        self.assertEqual(version.review_note, '')


class ForStoreIsolationTests(TenantTestCase):
    @classmethod
    def setUpClass(cls):
        super().setUpClass()
        cls.other = make_other_tenant()

    @classmethod
    def tearDownClass(cls):
        ThemeUploadJob.objects.filter(tenant__in=[cls.tenant, cls.other]).delete()
        ThemeVersion.objects.filter(theme__tier=Theme.TIER_STORE).delete()
        Theme.objects.filter(tier=Theme.TIER_STORE).delete()
        with schema_context('public'):
            Tenant.objects.filter(pk=cls.other.pk).delete()
        super().tearDownClass()

    def test_themes_scoped(self):
        mine = make_store_theme(self.tenant, 'acme-test-mine')
        theirs = make_store_theme(self.other, 'acme-test-theirs')
        self.assertEqual(list(Theme.objects.for_store(self.tenant)), [mine])
        self.assertEqual(list(Theme.objects.for_store(self.other)), [theirs])

    def test_versions_scoped(self):
        mine = ThemeVersion.objects.create(theme=make_store_theme(self.tenant, 'acme-test-vmine'), version='1.0.0',
                                           manifest={}, sha256='0' * 64, key_id='acme-test-key-store')
        theirs = ThemeVersion.objects.create(theme=make_store_theme(self.other, 'acme-test-vtheirs'), version='1.0.0',
                                             manifest={}, sha256='0' * 64, key_id='acme-test-key-store')
        self.assertEqual(list(ThemeVersion.objects.for_store(self.tenant)), [mine])
        self.assertEqual(list(ThemeVersion.objects.for_store(self.other)), [theirs])

    def test_jobs_scoped(self):
        mine = ThemeUploadJob.objects.create(tenant=self.tenant)
        theirs = ThemeUploadJob.objects.create(tenant=self.other)
        self.assertEqual(list(ThemeUploadJob.objects.for_store(self.tenant)), [mine])
        self.assertEqual(list(ThemeUploadJob.objects.for_store(self.other)), [theirs])

    def test_platform_themes_never_returned(self):
        Theme.objects.create(name='acme-test-plat', display_name='ACME-TEST', tier=Theme.TIER_PLATFORM)
        self.assertFalse(Theme.objects.for_store(self.tenant).exists())

    def test_none_tenant_is_empty(self):
        make_store_theme(self.tenant, 'acme-test-none')
        self.assertFalse(Theme.objects.for_store(None).exists())
        self.assertFalse(ThemeVersion.objects.for_store(None).exists())
        self.assertFalse(ThemeUploadJob.objects.for_store(None).exists())
        self.assertFalse(Theme.objects.for_store(Tenant()).exists())


class StoreThemeNameTests(TenantTestCase):
    def test_names_match_pattern(self):
        for display in ('ACME-TEST Summer Sale', '', '   ', '###', 'ÄÖ ünï', 'x' * 300, 'a_b c-d', '-' * 80, '123'):
            name = store_theme_name(self.tenant, display)
            self.assertRegex(name, NAME_RE, display)
            self.assertLessEqual(len(name), 50)
            self.assertTrue(name.startswith(f's{self.tenant.pk}-'))

    def test_empty_slug_falls_back(self):
        self.assertEqual(store_theme_name(self.tenant, '###'), f's{self.tenant.pk}-theme')

    def test_slugified(self):
        self.assertEqual(store_theme_name(self.tenant, 'ACME-TEST Shop'), f's{self.tenant.pk}-acme-test-shop')
