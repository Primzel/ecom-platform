import datetime
from io import StringIO
from unittest import mock

from django.core.management import CommandError, call_command
from django.db import connection
from django.test import SimpleTestCase
from django_tenants.test.cases import TenantTestCase

from apps.subscriptions.testing import put_on_unlimited_tier

COMMAND = 'import_from_prestashop'
CLIENT = 'apps.dashboard.catalogue.management.commands.import_from_prestashop.PrestaShopClient'
ADMIN_CLIENT = 'apps.dashboard.catalogue.management.commands.import_from_prestashop.AdminApiClient'


class PublicSchemaTests(SimpleTestCase):
    def test_refuses_public_schema(self):
        with mock.patch.object(connection, 'schema_name', 'public'):
            with self.assertRaisesMessage(CommandError, 'public schema'):
                call_command(COMMAND, 'https://shop.example.test', ws_key='TEST-KEY')


class CommandTests(TenantTestCase):
    @classmethod
    def setup_tenant(cls, tenant):
        tenant.name = 'ACME-TEST'
        tenant.paid_until = datetime.date(2099, 1, 1)
        tenant.on_trial = False

    def setUp(self):
        super().setUp()
        # Real plan gate runs; the legacy tier has every feature on.
        put_on_unlimited_tier(self.tenant)

    def test_rejects_non_http_host(self):
        with self.assertRaisesMessage(CommandError, 'http(s) URL'):
            call_command(COMMAND, 'file:///etc/passwd', ws_key='TEST-KEY')

    @mock.patch.dict('os.environ', {}, clear=True)
    def test_requires_key(self):
        with self.assertRaisesMessage(CommandError, 'PRESTASHOP_WS_KEY'):
            call_command(COMMAND, 'https://shop.example.test')

    @mock.patch.dict('os.environ', {'PRESTASHOP_WS_KEY': 'ENV-TEST-KEY'})
    def test_dry_run_uses_env_key_and_reports(self):
        with mock.patch(CLIENT) as client_cls:
            client = client_cls.return_value
            client.list.side_effect = lambda resource, **_: iter(
                [{'id': 1, 'reference': 'ACME-TEST-001', 'price': '1', 'name': 'X'}] if resource == 'products' else [])
            out = StringIO()
            call_command(COMMAND, 'https://shop.example.test', dry_run=True, stdout=out)

        client_cls.assert_called_once_with('https://shop.example.test', 'ENV-TEST-KEY')
        self.assertIn('[dry run] would have created 1', out.getvalue())
        self.assertNotIn('ENV-TEST-KEY', out.getvalue())

    @mock.patch.dict('os.environ', {'PRESTASHOP_CLIENT_ID': 'ACME-TEST-ID', 'PRESTASHOP_CLIENT_SECRET': 'ACME-TEST-SECRET',
                                    'PRESTASHOP_WS_KEY': 'ENV-TEST-KEY'})
    def test_prefers_admin_api_when_client_credentials_are_set(self):
        with mock.patch(ADMIN_CLIENT) as client_cls:
            client = client_cls.return_value
            client.list.side_effect = lambda path, **_: iter([{'productId': 1}] if path == 'products' else [])
            client.get.return_value = {'productId': 1, 'reference': 'ACME-TEST-001', 'names': {'en-US': 'X'},
                                       'priceTaxExcluded': '1', 'enabled': True}
            out = StringIO()
            call_command(COMMAND, 'https://shop.example.test', dry_run=True, stdout=out)

        client_cls.assert_called_once_with('https://shop.example.test', 'ACME-TEST-ID', 'ACME-TEST-SECRET')
        self.assertIn('would have created 1', out.getvalue())
        self.assertIn('via the Admin API', out.getvalue())
        self.assertNotIn('ACME-TEST-SECRET', out.getvalue())

    @mock.patch.dict('os.environ', {'PRESTASHOP_WS_KEY': 'ENV-TEST-KEY'}, clear=True)
    def test_admin_api_requires_both_client_credentials(self):
        with self.assertRaisesMessage(CommandError, 'PRESTASHOP_CLIENT_SECRET'):
            call_command(COMMAND, 'https://shop.example.test', api='admin')

    @mock.patch.dict('os.environ', {'PRESTASHOP_WS_KEY': 'ENV-TEST-KEY'}, clear=True)
    def test_runs_when_feature_enabled(self):
        with mock.patch(CLIENT) as client_cls:
            client = client_cls.return_value
            client.list.side_effect = lambda resource, **_: iter(
                [{'id': 1, 'reference': 'ACME-TEST-001', 'price': '1', 'name': 'X'}] if resource == 'products' else [])
            out = StringIO()
            call_command(COMMAND, 'https://shop.example.test', skip_images=True, stdout=out)

        client_cls.assert_called_once_with('https://shop.example.test', 'ENV-TEST-KEY')
        self.assertIn('created 1', out.getvalue())
        self.assertNotIn('ENV-TEST-KEY', out.getvalue())
