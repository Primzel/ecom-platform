from decimal import Decimal as D

from django.contrib.messages.storage.fallback import FallbackStorage
from django.test import RequestFactory
from oscar.apps.payment.exceptions import UnableToTakePayment

from apps.checkout.applicator import SurchargeApplicator
from apps.checkout.gateways import allowed_payment_methods, enabled_gateway_slugs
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
