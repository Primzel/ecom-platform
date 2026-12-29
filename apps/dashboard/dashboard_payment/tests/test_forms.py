from apps.dashboard.dashboard_payment.forms import PaymentMethodForm, allowed_gateways
from apps.dashboard.dashboard_payment.tests.utils import make_gateway, make_method
from apps.dashboard.settings.tests.utils import make_setting
from apps.subscriptions.tests.utils import SubscriptionTestCase, make_tier, set_value, subscribe

VALID = {'title': 'ACME-TEST Card', 'publishable_key': 'pk_test_FAKE_1111', 'secret_key': 'sk_test_FAKE_1111wxyz',
         'signing_secret_key': '', 'price_currency': 'GBP', 'currency_factory': '100', 'charges': '0'}


class PaymentMethodFormTests(SubscriptionTestCase):
    def setUp(self):
        super().setUp()
        tier = make_tier()
        set_value(tier, 'payments.gateway.stripe', enabled=True)
        set_value(tier, 'payments.gateway.paypal', enabled=False)
        subscribe(self.tenant, tier)
        self.stripe = make_gateway('stripe')
        self.paypal = make_gateway('paypal')

    def form(self, data, instance=None):
        return PaymentMethodForm(data=data, instance=instance, tenant=self.tenant)

    def test_only_tier_allowed_active_gateways_are_offered(self):
        make_gateway('easypaisa', is_active=False)
        self.assertEqual(list(allowed_gateways(self.tenant)), [self.stripe])
        self.assertEqual(list(self.form(None).fields['payment_gateway'].queryset), [self.stripe])

    def test_create_with_allowed_gateway(self):
        form = self.form(dict(VALID, payment_gateway=self.stripe.pk))
        self.assertTrue(form.is_valid(), form.errors)
        method = form.save()
        self.assertEqual(method.secret_key, 'sk_test_FAKE_1111wxyz')
        self.assertFalse(method.is_active)

    def test_crafted_disallowed_gateway_is_rejected(self):
        form = self.form(dict(VALID, payment_gateway=self.paypal.pk))
        self.assertFalse(form.is_valid())
        self.assertIn('payment_gateway', form.errors)

    def test_secret_required_on_create(self):
        form = self.form(dict(VALID, payment_gateway=self.stripe.pk, secret_key=''))
        self.assertFalse(form.is_valid())
        self.assertIn('secret_key', form.errors)

    def test_validation_rules(self):
        for field, value in (('charges', '-1'), ('currency_factory', '0')):
            with self.subTest(field=field, value=value):
                form = self.form(dict(VALID, payment_gateway=self.stripe.pk, **{field: value}))
                self.assertFalse(form.is_valid())
                self.assertIn(field, form.errors)

    def test_new_methods_charge_in_the_store_currency_whatever_is_posted(self):
        make_setting(currency='JPY')
        form = self.form(None)
        self.assertTrue(form.fields['price_currency'].disabled)
        self.assertEqual(form.initial['price_currency'], 'JPY')
        self.assertEqual(form.initial['currency_factory'], 1)
        form = self.form(dict(VALID, payment_gateway=self.stripe.pk, price_currency='EUR'))
        self.assertTrue(form.is_valid(), form.errors)
        self.assertEqual(form.save().price_currency, 'JPY')

    def test_edit_cannot_change_the_currency(self):
        method = make_method('stripe', price_currency='JPY', currency_factory=1)
        form = self.form(dict(VALID, secret_key='', price_currency='EUR', currency_factory='1'), instance=method)
        self.assertTrue(form.is_valid(), form.errors)
        self.assertEqual(form.save().price_currency, 'JPY')
        self.assertNotIn('price_currency', form.changed_field_names())

    def test_blank_secret_on_edit_keeps_value(self):
        method = make_method('stripe', signing_secret_key='whsec_test_FAKE_9999')
        # Same values as the instance except the title, so only the title counts as changed.
        form = self.form(dict(VALID, secret_key='', title='ACME-TEST Renamed', publishable_key=method.publishable_key,
                              price_currency=method.price_currency, currency_factory=str(method.currency_factory),
                              charges=str(method.charges)), instance=method)
        self.assertTrue(form.is_valid(), form.errors)
        form.save()
        method.refresh_from_db()
        self.assertEqual(method.secret_key, 'sk_test_FAKE_0000abcd')
        self.assertEqual(method.signing_secret_key, 'whsec_test_FAKE_9999')
        self.assertEqual(form.changed_field_names(), ['title'])

    def test_new_secret_on_edit_is_saved_and_reported_by_name(self):
        method = make_method('stripe')
        form = self.form(dict(VALID, title=method.title, secret_key='sk_test_FAKE_2222'), instance=method)
        self.assertTrue(form.is_valid(), form.errors)
        form.save()
        method.refresh_from_db()
        self.assertEqual(method.secret_key, 'sk_test_FAKE_2222')
        self.assertIn('secret_key', form.changed_field_names())

    def test_gateway_cannot_be_changed(self):
        method = make_method('stripe')
        form = self.form(dict(VALID, payment_gateway=self.paypal.pk), instance=method)
        self.assertTrue(form.is_valid(), form.errors)
        self.assertEqual(form.save().payment_gateway, self.stripe)

    def test_secrets_never_rendered(self):
        method = make_method('stripe', signing_secret_key='whsec_test_FAKE_9999')
        html = str(self.form(None, instance=method))
        self.assertNotIn('sk_test_FAKE_0000abcd', html)
        self.assertNotIn('whsec_test_FAKE_9999', html)
        self.assertIn('abcd', html)  # last four characters as a hint
