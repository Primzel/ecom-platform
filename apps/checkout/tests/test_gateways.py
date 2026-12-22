from decimal import Decimal as D
from unittest import mock

from django.contrib.messages.storage.fallback import FallbackStorage
from django.test import RequestFactory, override_settings
from oscar.apps.payment.exceptions import UnableToTakePayment

from apps.checkout.applicator import SurchargeApplicator
from apps.checkout.gateways import allowed_payment_methods, as_int, enabled_gateway_slugs
from apps.checkout.views import PaymentDetailsView
from apps.payment.models import PaymentMethod
from apps.subscriptions.tests.utils import SubscriptionTestCase, make_tier, set_value, subscribe
from primzel.payment_gateways.models import AvailablePaymentGateway


def make_method(slug, charges=0):
    gateway, _ = AvailablePaymentGateway.objects.get_or_create(slug=slug, defaults={'name': slug, 'is_active': True})
    return PaymentMethod.objects.create(title='ACME-TEST {}'.format(slug), payment_gateway=gateway,
                                        publishable_key='ACME-TEST-pub', secret_key='ACME-TEST-sec',
                                        charges=charges, is_active=True)


class GatewayTests(SubscriptionTestCase):
    def setUp(self):
        super().setUp()
        tier = make_tier()
        set_value(tier, 'payments.gateway.cod', enabled=True)
        set_value(tier, 'payments.gateway.stripe', enabled=False)
        subscribe(self.tenant, tier)
        self.cod = make_method('cod', charges=5)
        self.stripe = make_method('stripe', charges=5)
        self.unknown = make_method('acme-test-gateway')
        self.paypal = make_method('paypal')

    def _view(self, post=None, session=None):
        request = RequestFactory().post('/checkout/payment-details/', post or {})
        request.session = session if session is not None else {}
        request._messages = FallbackStorage(request)
        view = PaymentDetailsView()
        view.request = request
        return view, request

    def test_only_enabled_registered_gateways(self):
        self.assertIn('cod', enabled_gateway_slugs(self.tenant))
        self.assertEqual(set(allowed_payment_methods()), {self.cod})

    def test_listing_defers_secrets_and_loads_them_on_access(self):
        method = allowed_payment_methods().get(pk=self.cod.pk)
        self.assertIn('secret_key', method.get_deferred_fields())
        self.assertIn('signing_secret_key', method.get_deferred_fields())
        self.assertEqual(method.secret_key, 'ACME-TEST-sec')

    def test_context_processor_lists_only_allowed(self):
        from apps.dashboard.settings.context_processors import store
        self.assertEqual(set(store(RequestFactory().get('/'))['payment_methods']), {self.cod})

    def test_posting_disabled_gateway_is_refused(self):
        view, request = self._view({'payment_method': self.stripe.pk})
        response = view.handle_payment_details_submission(request)
        self.assertEqual(response.status_code, 302)
        with self.assertRaises(UnableToTakePayment):
            view.handle_payment('ACME-TEST-001', None)

    def test_unregistered_gateway_is_refused(self):
        view, request = self._view({'payment_method': self.unknown.pk})
        self.assertEqual(view.handle_payment_details_submission(request).status_code, 302)
        with self.assertRaises(UnableToTakePayment):
            view.handle_payment('ACME-TEST-001', None)

    def test_disabled_gateway_in_session_is_refused(self):
        view, request = self._view(session={'selected_payment_method': self.stripe.pk})
        self.assertIsNone(view.get_allowed_payment_method(request))
        with self.assertRaises(UnableToTakePayment):
            view.handle_payment('ACME-TEST-001', None)

    def test_garbage_payment_method_is_refused(self):
        view, request = self._view({'payment_method': 'not-a-number'})
        self.assertIsNone(view.get_allowed_payment_method(request))

    def test_allowed_gateway_is_accepted(self):
        view, request = self._view({'payment_method': self.cod.pk})
        self.assertEqual(view.get_allowed_payment_method(request), self.cod)

    def test_surcharge_not_applied_for_disabled_gateway(self):
        request = RequestFactory().post('/', {'payment_method': self.stripe.pk})
        request.session = {}
        self.assertEqual(SurchargeApplicator(request=request).get_surcharges(basket=None), ())
        request = RequestFactory().post('/', {'payment_method': self.cod.pk})
        request.session = {}
        charges = SurchargeApplicator(request=request).get_surcharges(basket=None)
        self.assertEqual(charges[0].incl_tax, D('5'))

    def test_as_int(self):
        self.assertEqual(as_int('7'), 7)
        self.assertIsNone(as_int('x'))
        self.assertIsNone(as_int(None))

    def test_non_feature_key_never_enables_gateway(self):
        from apps.subscriptions.resolver import Entitlements
        fake = Entitlements(status='active', values={'payments.gateway.acme-test-gateway': 5,
                                                     'payments.gateway.cod': True})
        with override_settings(SUBSCRIPTIONS_STRICT_KEYS=False), mock.patch('apps.checkout.gateways.get_entitlements', return_value=fake):
            self.assertEqual(enabled_gateway_slugs(self.tenant), {'cod'})

    def test_render_preview_does_not_store_disallowed_value(self):
        view, request = self._view({'payment_method': self.stripe.pk})
        with mock.patch('oscar.apps.checkout.views.PaymentDetailsView.render_preview', return_value='ok'):
            view.render_preview(request)
        self.assertIsNone(request.session['selected_payment_method'])

    def test_place_order_does_not_redirect_for_disallowed_method(self):
        view, request = self._view({'payment_method': self.stripe.pk})
        with mock.patch('oscar.apps.checkout.views.PaymentDetailsView.handle_place_order_submission',
                        return_value='response'):
            with mock.patch('primzel.payment_gateways.gateway.stripe.client.Client.redirect', create=True) as redirect:
                self.assertEqual(view.handle_place_order_submission(request), 'response')
        redirect.assert_not_called()

    def test_context_processor_returns_nothing_on_public_schema(self):
        from django_tenants.utils import get_public_schema_name

        from apps.dashboard.settings.context_processors import store
        with mock.patch('apps.dashboard.settings.context_processors.connection') as conn:
            conn.schema_name = get_public_schema_name()
            self.assertEqual(store(RequestFactory().get('/')), {})

    # A payment already captured in the browser is never lost, even if the tier dropped the gateway meanwhile.
    PAYLOAD = '{"id": "ACME-TEST-CAPTURE-001"}'

    def test_disallowed_paypal_with_capture_is_accepted_and_logged(self):
        view, request = self._view({'payment_method': self.paypal.pk, 'paypal_transaction_detail_object': self.PAYLOAD})
        request.basket = mock.Mock(id=4242)
        with self.assertLogs('primzel.subscriptions', level='WARNING') as logs:
            self.assertEqual(view.get_allowed_payment_method(request, allow_captured=True), self.paypal)
            with mock.patch('oscar.apps.checkout.views.PaymentDetailsView.render_preview', return_value='ok'):
                self.assertEqual(view.handle_payment_details_submission(request), 'ok')
        output = '\n'.join(logs.output)
        self.assertEqual(len(logs.records), 1)
        # Logged before the order exists: the payment is presented, not yet accepted.
        self.assertIn('captured payment for disallowed gateway presented', output)
        self.assertIn('schema={}'.format(self.tenant.schema_name), output)
        self.assertIn('basket_id=4242', output)
        self.assertIn('gateway=paypal', output)
        self.assertNotIn('ACME-TEST-CAPTURE-001', output)

    def test_disallowed_paypal_without_capture_is_refused(self):
        view, request = self._view({'payment_method': self.paypal.pk})
        self.assertIsNone(view.get_allowed_payment_method(request, allow_captured=True))
        self.assertEqual(view.handle_payment_details_submission(request).status_code, 302)
        with self.assertRaises(UnableToTakePayment):
            view.handle_payment('ACME-TEST-001', None)

    def test_disallowed_other_gateway_with_junk_paypal_field_is_refused(self):
        view, request = self._view({'payment_method': self.stripe.pk, 'paypal_transaction_detail_object': self.PAYLOAD})
        self.assertIsNone(view.get_allowed_payment_method(request, allow_captured=True))
        with self.assertRaises(UnableToTakePayment):
            view.handle_payment('ACME-TEST-001', None)

    def test_capture_exception_is_opt_in(self):
        view, request = self._view({'payment_method': self.paypal.pk, 'paypal_transaction_detail_object': self.PAYLOAD})
        self.assertIsNone(view.get_allowed_payment_method(request))

    def test_handle_payment_proceeds_for_captured_paypal(self):
        view, request = self._view({'payment_method': self.paypal.pk, 'paypal_object_str': self.PAYLOAD})
        client = mock.Mock()
        client.Client.handle_payment.return_value = (mock.Mock(), True)
        total = mock.Mock(currency='USD', incl_tax=D('1'))
        with mock.patch('apps.checkout.views.Source'), mock.patch.object(view, 'add_payment_source') as add, \
                mock.patch('apps.checkout.views.importlib.import_module', return_value=client), \
                self.assertLogs('primzel.subscriptions'):
            view.handle_payment('ACME-TEST-001', total)
        add.assert_called_once()
        self.assertEqual(view._payment_method, self.paypal)


class GatewayRedirectAfterOrderTests(GatewayTests):
    """#72: a gateway's redirect step runs only after an order was placed, never after a refused payment."""

    def _submit(self, place_order):
        view, request = self._view({'payment_method': self.cod.pk})
        view._payment_method = self.cod  # handle_payment sets this before the gateway is called
        refused = mock.Mock(status_code=200)
        parent = PaymentDetailsView.__mro__[1]

        def oscar_submit(self_, request):
            if place_order:
                return self_.handle_successful_order(mock.Mock(number='ACME-TEST-100001'))
            return refused  # Oscar re-renders the preview with the payment error

        client = mock.Mock()
        client.Client.redirect.return_value = mock.Mock(status_code=200, name='redirect')
        with mock.patch.object(parent, 'handle_place_order_submission', oscar_submit), \
                mock.patch.object(parent, 'handle_successful_order', return_value=mock.Mock(status_code=302)), \
                mock.patch('apps.checkout.views.importlib.import_module', return_value=client), \
                mock.patch.object(view, 'build_submission', return_value={}):
            response = view.handle_place_order_submission(request)
        return response, client.Client.redirect, refused

    def test_refused_payment_returns_oscar_response_without_redirect(self):
        response, redirect, refused = self._submit(place_order=False)
        redirect.assert_not_called()
        self.assertIs(response, refused)

    def test_placed_order_goes_through_the_gateway_redirect(self):
        response, redirect, _ = self._submit(place_order=True)
        redirect.assert_called_once()
        self.assertIs(response, redirect.return_value)
