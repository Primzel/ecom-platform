import datetime

from django.core.cache import cache
from django.db import connection
from django_tenants.utils import get_tenant_model, schema_context

from apps.dashboard.integrations import services, zones
from apps.dashboard.integrations.tests.utils import TenantTestCase, manager
from apps.subscriptions.testing import put_on_unlimited_tier


class IsolationTests(TenantTestCase):
    @classmethod
    def setUpClass(cls):
        super().setUpClass()
        with schema_context('public'):
            cls.other = get_tenant_model()(schema_name='acme_test_b', name='ACME-TEST Other',
                                           paid_until=datetime.date(2099, 1, 1), on_trial=False)
            cls.other.save(verbosity=0)  # creates and migrates the schema
            put_on_unlimited_tier(cls.other)

    @classmethod
    def tearDownClass(cls):
        with schema_context('public'):
            cls.other.delete(force_drop=True)
        super().tearDownClass()

    def test_one_store_never_sees_another_stores_tags(self):
        cache.clear()
        services.save_integration('ga4', {'enabled': True, 'config': {'measurement_id': 'G-TEST0001'}}, None,
                                  manager())
        self.assertTrue(services.active_tags(self.tenant, zones.GENERAL).has_any)
        with schema_context(self.other.schema_name):
            connection.set_tenant(self.other)
            try:
                self.assertFalse(services.active_tags(self.other, zones.GENERAL).has_any)
                self.assertNotEqual(services.cache_key(), 'integrations:v1:{}'.format(self.tenant.schema_name))
            finally:
                connection.set_tenant(self.tenant)
