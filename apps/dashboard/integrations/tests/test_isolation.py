"""Two stores, both directions: nothing one store saves is read, rendered or cached for the other."""
import datetime

from django.core.cache import cache
from django.test import override_settings
from django.urls import reverse
from django_tenants.test.client import TenantClient
from django_tenants.utils import get_tenant_domain_model, get_tenant_model, schema_context, tenant_context

from apps.dashboard.integrations import services, zones
from apps.dashboard.integrations.models import ConsentSettings, CustomScript, Integration, IntegrationEvent
from apps.dashboard.integrations.tests.utils import TenantTestCase, grant, make_user, script_data
from apps.subscriptions.resolver import invalidate_tenant
from apps.subscriptions.testing import put_on_unlimited_tier

NS = 'dashboard:integrations:'
ID_A, ID_B = 'G-TESTAAAA1', 'G-TESTBBBB1'
SCRIPT_A, SCRIPT_B = 'ACME-TEST-A-SCRIPT', 'ACME-TEST-B-SCRIPT'
TEXT_A, TEXT_B = 'ACME-TEST-A-BANNER', 'ACME-TEST-B-BANNER'
OTHER_SCHEMA = 'acme_test_b'


def drop_other_tenant():
    with schema_context('public'):
        tenant = get_tenant_model().objects.filter(schema_name=OTHER_SCHEMA).first()
        if tenant:
            tenant.delete(force_drop=True)


def counts():
    return (CustomScript.objects.count(), ConsentSettings.objects.count(), IntegrationEvent.objects.count(),
            Integration.objects.count())


class IsolationTests(TenantTestCase):
    @classmethod
    def setUpClass(cls):
        super().setUpClass()
        cls.addClassCleanup(drop_other_tenant)  # registered before creation: dropped even if setup fails midway
        with schema_context('public'):
            cls.other = get_tenant_model()(schema_name=OTHER_SCHEMA, name='ACME-TEST Other',
                                           paid_until=datetime.date(2099, 1, 1), on_trial=False)
            cls.other.save(verbosity=0)  # creates and migrates the schema
            get_tenant_domain_model().objects.create(domain='acme-test-b.example.test', tenant=cls.other,
                                                     is_primary=True)
            put_on_unlimited_tier(cls.other)

    def setUp(self):
        super().setUp()
        storages = override_settings(STORAGES={
            'default': {'BACKEND': 'django.core.files.storage.FileSystemStorage'},
            'staticfiles': {'BACKEND': 'django.contrib.staticfiles.storage.StaticFilesStorage'},
        })
        storages.enable()
        self.addCleanup(storages.disable)
        for tenant in (self.tenant, self.other):
            invalidate_tenant(tenant)
            self.addCleanup(invalidate_tenant, tenant)
        cache.clear()

    def admin_in(self, tenant, username):
        with tenant_context(tenant):
            return grant(make_user(username, staff=True), 'manage_integrations', 'manage_custom_scripts')

    def write_store(self, tenant, user, ga4_id, script_name, banner_text):
        with tenant_context(tenant):
            services.save_integration('ga4', {'enabled': True, 'config': {'measurement_id': ga4_id}}, None, user)
            services.create_script(script_data(name=script_name), user, True)
            services.save_consent({'banner_enabled': True, 'banner_text': banner_text, 'privacy_url': ''}, None,
                                  user)

    def test_two_way_isolation_across_models_cache_and_dashboard(self):
        user_a = self.admin_in(self.tenant, 'acme-test-admin-a')
        user_b = self.admin_in(self.other, 'acme-test-admin-b')
        with tenant_context(self.other):
            before_b = counts()
        self.write_store(self.tenant, user_a, ID_A, SCRIPT_A, TEXT_A)

        # Every model: A's writes left B's tables untouched, and A's rows exist (positive control).
        with tenant_context(self.other):
            self.assertEqual(counts(), before_b)
            self.assertFalse(CustomScript.objects.filter(name=SCRIPT_A).exists())
            self.assertFalse(ConsentSettings.objects.filter(banner_text=TEXT_A).exists())
            self.assertFalse(IntegrationEvent.objects.exists())
        with tenant_context(self.tenant):
            self.assertTrue(CustomScript.objects.filter(name=SCRIPT_A).exists())
            self.assertTrue(ConsentSettings.objects.filter(banner_text=TEXT_A).exists())
            self.assertTrue(IntegrationEvent.objects.exists())

        self.write_store(self.other, user_b, ID_B, SCRIPT_B, TEXT_B)
        with tenant_context(self.tenant):
            self.assertEqual(list(CustomScript.objects.values_list('name', flat=True)), [SCRIPT_A])
            self.assertEqual(ConsentSettings.objects.get().banner_text, TEXT_A)
            self.assertEqual(list(Integration.objects.values_list('config', flat=True)),
                             [{'measurement_id': ID_A}])
        with tenant_context(self.other):
            self.assertEqual(list(CustomScript.objects.values_list('name', flat=True)), [SCRIPT_B])
            self.assertEqual(ConsentSettings.objects.get().banner_text, TEXT_B)
            self.assertEqual(list(Integration.objects.values_list('config', flat=True)),
                             [{'measurement_id': ID_B}])

        # Storefront config, both directions: each store has only its own ID and script.
        cache.clear()
        with tenant_context(self.tenant):
            tags_a = services.active_tags(self.tenant, zones.GENERAL)
            key_a = services.cache_key()
        with tenant_context(self.other):
            tags_b = services.active_tags(self.other, zones.GENERAL)
            key_b = services.cache_key()
        self.assertEqual([config for _p, config in tags_a.integrations], [{'measurement_id': ID_A}])
        self.assertEqual([config for _p, config in tags_b.integrations], [{'measurement_id': ID_B}])
        self.assertEqual(tags_a.consent['banner_text'], TEXT_A)
        self.assertEqual(tags_b.consent['banner_text'], TEXT_B)
        self.assertEqual(len(tags_a.scripts), 1)
        self.assertEqual(len(tags_b.scripts), 1)

        # Separate cache entries, each holding only its own store's data.
        self.assertNotEqual(key_a, key_b)
        cached_a, cached_b = cache.get(key_a), cache.get(key_b)
        self.assertIsNotNone(cached_a)
        self.assertIsNotNone(cached_b)
        self.assertNotEqual(cached_a, cached_b)
        self.assertIn(ID_A, repr(cached_a))
        self.assertNotIn(ID_B, repr(cached_a))
        self.assertIn(ID_B, repr(cached_b))
        self.assertNotIn(ID_A, repr(cached_b))

        # A tenant/connection mismatch fails closed.
        with tenant_context(self.tenant):
            self.assertFalse(services.active_tags(self.other, zones.GENERAL).has_any)

        # Dashboard pages through each store's own host.
        pages = [reverse(NS + 'integration-list'), reverse(NS + 'script-list'), reverse(NS + 'activity')]
        for tenant, user, mine, theirs in ((self.tenant, user_a, (SCRIPT_A, 'acme-test-admin-a'),
                                            (SCRIPT_B, ID_B, 'acme-test-admin-b')),
                                           (self.other, user_b, (SCRIPT_B, 'acme-test-admin-b'),
                                            (SCRIPT_A, ID_A, 'acme-test-admin-a'))):
            client = TenantClient(tenant)
            with tenant_context(tenant):  # the session row must be written in that store's schema
                client.force_login(user)
            body = ''
            for url in pages:
                response = client.get(url)
                self.assertEqual(response.status_code, 200, (tenant.schema_name, url, response.get('Location')))
                body += response.content.decode()
            for marker in mine:
                self.assertIn(marker, body)
            for marker in theirs:
                self.assertNotIn(marker, body)
