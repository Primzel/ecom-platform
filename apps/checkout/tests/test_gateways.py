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


def make_factor_method(title, slug, charges, factor, currency='USD'):
    method = make_method(slug, charges=charges)
    method.title, method.currency_factory, method.price_currency = title, factor, currency
    method.save()
    return method


class SurchargeCurrencyFactorTests(SubscriptionTestCase):
    """#77: the fee is in major units; the currency factor is applied only at the gateway boundary."""

    def setUp(self):
        super().setUp()
        tier = make_tier()
        set_value(tier, 'payments.gateway.cod', enabled=True)
        set_value(tier, 'payments.gateway.stripe', enabled=True)
        subscribe(self.tenant, tier)

    def _surcharge(self, method):
        request = RequestFactory().post('/', {'payment_method': method.pk})
        request.session = {}
        return SurchargeApplicator(request=request).get_surcharges(basket=None)

    def test_factor_100_fee_is_not_multiplied(self):
        method = make_factor_method('ACME-TEST Stripe + fee', 'stripe', D('2.50'), 100)
        (charge,) = self._surcharge(method)
        self.assertEqual(charge.excl_tax, D('2.50'))
        self.assertEqual(charge.incl_tax, D('2.50'))

    def test_factor_1_fee_is_unchanged(self):
        method = make_factor_method('ACME-TEST COD + fee', 'cod', D('2.50'), 1)
        (charge,) = self._surcharge(method)
        self.assertEqual(charge.incl_tax, D('2.50'))

    def test_zero_decimal_currency_fee(self):
        method = make_factor_method('ACME-TEST Stripe JPY + fee', 'stripe', D('300'), 1, currency='JPY')
        (charge,) = self._surcharge(method)
        self.assertEqual(charge.incl_tax, D('300'))

    def test_three_decimal_fee_rounds_half_up_to_cents(self):
        method = make_factor_method('ACME-TEST Stripe + fee', 'stripe', D('2.505'), 100)
        (charge,) = self._surcharge(method)
        self.assertEqual(charge.incl_tax, D('2.51'))
        self.assertEqual(charge.excl_tax, D('2.51'))

    def test_zero_fee_adds_no_surcharge(self):
        method = make_factor_method('ACME-TEST Stripe', 'stripe', D('0'), 100)
        self.assertEqual(self._surcharge(method), ())


class StripeMinorUnitsTests(SubscriptionTestCase):
    """#77: Stripe amounts are converted to minor units once, rounding half up."""

    def _handle(self, total_incl_tax, factor):
        from primzel.payment_gateways.gateway.stripe import client as stripe_client
        method = mock.Mock(title='ACME-TEST Stripe', secret_key='ACME-TEST-sk', currency_factory=factor)
        request = mock.Mock(basket=mock.Mock(id=1))
        view = mock.Mock()
        view.is_stripe_payment.return_value = 'ACME-TEST-tok'
        total = mock.Mock(incl_tax=total_incl_tax, currency='USD')
        with mock.patch.object(stripe_client.Client, 'create_intent') as create_intent:
            stripe_client.Client.handle_payment(request, view, total, method)
        return create_intent.call_args.kwargs['amount']

    def test_basket_with_fee_and_shipping(self):
        # 10.00 basket + 5.00 shipping + 2.50 fee
        self.assertEqual(self._handle(D('17.50'), 100), 1750)

    def test_amount_rounds_half_up(self):
        from primzel.payment_gateways.gateway.stripe.amounts import to_minor_units
        self.assertEqual(to_minor_units(D('17.505'), 100), 1751)
        self.assertEqual(to_minor_units(D('0.285'), 100), 29)  # float maths would give 28
        self.assertEqual(to_minor_units(D('300'), 1), 300)
        self.assertIsInstance(to_minor_units(D('1'), 100), int)

    def test_fee_of_2_505_adds_251_minor_units(self):
        self.assertEqual(self._handle(D('17.51'), 100) - self._handle(D('15.00'), 100), 251)

    def test_webhook_records_major_units_as_decimal(self):
        from primzel.payment_gateways.gateway.stripe import action
        event = mock.Mock(type='charge.succeeded', id='ACME-TEST-evt')
        event.data.object.amount = 1751
        event.data.object.metadata.basket_id = 1
        method = mock.Mock(currency_factory=100, signing_secret_key='ACME-TEST-whsec', publishable_key='ACME-TEST-pk')
        request = mock.Mock(body=b'{}', META={'HTTP_STRIPE_SIGNATURE': 'ACME-TEST-sig'})
        with mock.patch.object(action.stripe.Webhook, 'construct_event', return_value=event), \
                mock.patch.object(action, 'PaymentEvent') as payment_event, \
                mock.patch.object(action, 'PaymentEventType') as event_type, \
                mock.patch.object(action, 'Order'):
            event_type.objects.get_or_create.return_value = (mock.Mock(), False)
            response = action.ipn_callback(request, method)
        self.assertEqual(response.status_code, 200)
        amount = payment_event.call_args.kwargs['amount']
        self.assertIsInstance(amount, D)
        self.assertEqual(amount, D('17.51'))
