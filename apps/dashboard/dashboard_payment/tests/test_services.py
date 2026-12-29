from unittest import mock

from django.core.exceptions import PermissionDenied

from apps.dashboard.dashboard_payment import services
from apps.dashboard.dashboard_payment.forms import PaymentMethodForm
from apps.dashboard.dashboard_payment.tests.utils import CHANGE_PERM, VIEW_PERM, grant, make_gateway, make_method, make_user
from apps.payment.models import PaymentMethod
from apps.subscriptions.tests.utils import SubscriptionTestCase, make_tier, set_value, subscribe

FORM = {'title': 'ACME-TEST Card', 'publishable_key': 'pk_test_FAKE_1111', 'secret_key': 'sk_test_FAKE_1111wxyz',
        'signing_secret_key': '', 'price_currency': 'GBP', 'currency_factory': '100', 'charges': '0'}


class ServiceTests(SubscriptionTestCase):
    def setUp(self):
        super().setUp()
        tier = make_tier()
        set_value(tier, 'payments.gateway.stripe', enabled=True)
        set_value(tier, 'payments.gateway.paypal', enabled=False)
        subscribe(self.tenant, tier)
        self.stripe = make_gateway('stripe')
        self.editor = grant(make_user('acme-test-editor', staff=True), CHANGE_PERM)
        self.viewer = grant(make_user('acme-test-viewer', staff=True), VIEW_PERM)

    def form(self, **data):
        return PaymentMethodForm(data=dict(FORM, payment_gateway=self.stripe.pk, **data), tenant=self.tenant)

    def test_user_can(self):
        self.assertTrue(services.user_can(self.editor, CHANGE_PERM))
        self.assertFalse(services.user_can(self.viewer, CHANGE_PERM))
        self.assertTrue(services.user_can(self.viewer, VIEW_PERM))
        not_staff = grant(make_user('acme-test-customer'), VIEW_PERM)
        self.assertFalse(services.user_can(not_staff, VIEW_PERM))
        self.assertFalse(services.user_can(None, VIEW_PERM))

    def test_create_logs_names_never_values(self):
        form = self.form()
        self.assertTrue(form.is_valid(), form.errors)
        with self.assertLogs('primzel.audit', 'INFO') as logs:
            method = services.save_payment_method(self.editor, form)
        line = logs.output[0]
        self.assertIn('action=created', line)
        self.assertIn('method_id={}'.format(method.pk), line)
        self.assertIn('gateway=stripe', line)
        self.assertIn('secret_key', line)
        self.assertNotIn('sk_test_FAKE_1111wxyz', '\n'.join(logs.output))

    def test_save_without_permission_is_refused_and_logged(self):
        form = self.form()
        self.assertTrue(form.is_valid(), form.errors)
        with self.assertLogs('primzel.audit', 'WARNING') as logs, self.assertRaises(PermissionDenied):
            services.save_payment_method(self.viewer, form)
        self.assertIn('outcome=denied', logs.output[0])
        self.assertFalse(PaymentMethod.objects.exists())

    def test_activate_allowed_gateway(self):
        method = make_method('stripe')
        with self.assertLogs('primzel.audit', 'INFO') as logs:
            services.set_active(self.editor, method.pk, True)
        method.refresh_from_db()
        self.assertTrue(method.is_active)
        self.assertIn('action=activated', logs.output[0])

    def test_activate_disallowed_gateway_is_refused(self):
        method = make_method('paypal')
        with self.assertLogs('primzel.audit', 'WARNING'), self.assertRaises(services.GatewayNotAllowed):
            services.set_active(self.editor, method.pk, True)
        method.refresh_from_db()
        self.assertFalse(method.is_active)

    def test_activate_gateway_that_cannot_take_the_currency_is_refused(self):
        method = make_method('easypaisa', price_currency='EUR')
        # The tier allows it: only the currency check is under test.
        with mock.patch.object(services, 'gateway_allowed', return_value=True), \
                self.assertLogs('primzel.audit', 'WARNING') as logs, \
                self.assertRaises(services.CurrencyNotSupported):
            services.set_active(self.editor, method.pk, True)
        self.assertIn('reason=currency_not_supported', logs.output[0])
        method.refresh_from_db()
        self.assertFalse(method.is_active)

    def test_deactivate_is_always_allowed(self):
        method = make_method('paypal', is_active=True)
        services.set_active(self.editor, method.pk, False)
        method.refresh_from_db()
        self.assertFalse(method.is_active)

    def test_set_active_needs_permission(self):
        method = make_method('stripe')
        with self.assertRaises(PermissionDenied):
            services.set_active(self.viewer, method.pk, True)

    def test_unknown_id(self):
        with self.assertRaises(PaymentMethod.DoesNotExist):
            services.set_active(self.editor, 999999, True)

    def test_gateway_allowed(self):
        self.assertTrue(services.gateway_allowed(make_method('stripe')))
        self.assertFalse(services.gateway_allowed(make_method('paypal')))
