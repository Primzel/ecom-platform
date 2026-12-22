"""#72: the Easypaisa endpoint is configured per environment; development never falls back to production."""
from types import SimpleNamespace
from unittest import mock

from django.test import SimpleTestCase, override_settings
from oscar.apps.payment.exceptions import UnableToTakePayment

from primzel.payment_gateways.gateway.easypaisa import client
from primzel.payment_gateways.gateway.easypaisa.client import Client, PRODUCTION_ENDPOINT, endpoint_url

SANDBOX_URL = 'https://sandbox.example.test/easypay/Index.jsf'


class EasypaisaEndpointTests(SimpleTestCase):
    @override_settings(DEBUG=False, EASYPAISA_ENDPOINT_URL='')
    def test_production_default_only_when_debug_is_off(self):
        self.assertEqual(endpoint_url(), PRODUCTION_ENDPOINT)

    @override_settings(DEBUG=True, EASYPAISA_ENDPOINT_URL='')
    def test_development_has_no_default(self):
        self.assertIsNone(endpoint_url())

    @override_settings(DEBUG=True, EASYPAISA_ENDPOINT_URL=SANDBOX_URL)
    def test_configured_endpoint_is_used(self):
        self.assertEqual(endpoint_url(), SANDBOX_URL)

    @override_settings(DEBUG=False, EASYPAISA_ENDPOINT_URL='http://sandbox.example.test/easypay')
    def test_non_https_endpoint_is_refused(self):
        self.assertIsNone(endpoint_url())

    @override_settings(DEBUG=False, EASYPAISA_ENDPOINT_URL='javascript:alert(1)')
    def test_non_url_endpoint_is_refused(self):
        self.assertIsNone(endpoint_url())

    def test_is_production(self):
        with override_settings(DEBUG=True, EASYPAISA_ENDPOINT_URL=SANDBOX_URL):
            self.assertFalse(client.is_production_endpoint())
        with override_settings(DEBUG=False, EASYPAISA_ENDPOINT_URL=''):
            self.assertTrue(client.is_production_endpoint())

    @override_settings(DEBUG=True, EASYPAISA_ENDPOINT_URL='')
    def test_payment_is_refused_before_the_order_when_no_endpoint(self):
        method = SimpleNamespace(title='ACME-TEST Easypaisa')
        with mock.patch.object(client.SourceType.objects, 'get_or_create') as get_or_create:
            with self.assertRaises(UnableToTakePayment) as raised:
                Client.handle_payment(mock.Mock(), mock.Mock(), mock.Mock(), method)
        get_or_create.assert_not_called()
        self.assertNotIn('easypay', str(raised.exception).lower())

    @override_settings(DEBUG=True, EASYPAISA_ENDPOINT_URL=SANDBOX_URL)
    def test_redirect_posts_to_the_configured_endpoint(self):
        order = SimpleNamespace(number='100001', total_incl_tax=10)
        request = mock.Mock(**{'build_absolute_uri.return_value': 'http://acme-test.localhost/',
                               'user.is_authenticated': False})
        method = SimpleNamespace(publishable_key='ACME-TEST-1', signing_secret_key='ACME-TEST-hash')
        with mock.patch.object(client.Order.objects, 'get', return_value=order), \
                mock.patch.object(client, 'render') as render:
            Client.redirect(request, method, basket=mock.Mock())
        self.assertEqual(render.call_args.args[2]['form_action'], SANDBOX_URL)

    @override_settings(DEBUG=True, EASYPAISA_ENDPOINT_URL='')
    def test_redirect_refuses_without_an_endpoint(self):
        with mock.patch.object(client.Order.objects, 'get') as get, mock.patch.object(client, 'render') as render:
            with self.assertRaises(UnableToTakePayment):
                Client.redirect(mock.Mock(), SimpleNamespace(), basket=mock.Mock())
        render.assert_not_called()
        get.assert_not_called()
