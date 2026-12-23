from django.db import connection
from django.test import RequestFactory

from apps.dashboard.configurable_menu.tests.utils import TenantTestCase
from apps.dashboard.settings.context_processors import store


class StoreContextProcessorTests(TenantTestCase):
    def test_store_schema_gets_store_settings(self):
        context = store(RequestFactory().get('/'))
        self.assertIn('setting', context)
        self.assertIn('payment_methods', context)

    def test_public_schema_gets_nothing(self):
        # The public schema (platform admin) has no store settings or payment tables.
        connection.set_schema_to_public()
        self.addCleanup(connection.set_tenant, self.tenant)
        self.assertEqual(store(RequestFactory().get('/')), {})

    def test_store_schema_gets_the_footer(self):
        context = store(RequestFactory().get('/'))
        self.assertEqual(context['footer']['features'], [])
        self.assertEqual(context['footer']['social'], [])
