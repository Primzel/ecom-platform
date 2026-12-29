"""Changing the store currency: relabel prices, open baskets and payment methods in one go. All data is obviously
fake (ACME-TEST, example.test, sk_test_FAKE)."""
from decimal import Decimal

from django.core.exceptions import PermissionDenied
from oscar.core.loading import get_model

from apps.dashboard.ajax import ActionError, InvalidData
from apps.dashboard.dashboard_payment.tests.utils import make_method, make_payment
from apps.dashboard.settings import services
from apps.dashboard.settings.models import Setting
from apps.dashboard.settings.tests.test_currency import make_stockrecord
from apps.dashboard.settings.tests.utils import TenantTestCase, make_setting, make_user
from apps.payment.models import PaymentMethod

Basket = get_model('basket', 'Basket')
Line = get_model('basket', 'Line')
Order = get_model('order', 'Order')
StockRecord = get_model('partner', 'StockRecord')


def make_admin(username='acme-test-admin'):
    user = make_user(username, staff=True)
    user.is_superuser = True
    user.save()
    return user


def make_basket_line(stockrecord, status, reference):
    basket = Basket.objects.create()  # Oscar only adds lines to an open basket
    line = Line.objects.create(basket=basket, product=stockrecord.product, stockrecord=stockrecord,
                               line_reference=reference, quantity=1, price_currency=stockrecord.price_currency,
                               price_excl_tax=stockrecord.price, price_incl_tax=stockrecord.price)
    Basket.objects.filter(pk=basket.pk).update(status=status)
    return line


class ChangeCurrencyTests(TenantTestCase):
    def setUp(self):
        super().setUp()
        self.setting = make_setting(currency='USD')
        self.admin = make_admin()
        self.record = make_stockrecord('USD', 'ACME-TEST-001')
        make_stockrecord('USD', 'ACME-TEST-002')
        self.open_line = make_basket_line(self.record, Basket.OPEN, 'acme-test-open')
        self.saved_line = make_basket_line(self.record, Basket.SAVED, 'acme-test-saved')
        self.frozen_line = make_basket_line(self.record, Basket.FROZEN, 'acme-test-frozen')
        self.order = make_payment('ACME-TEST-100001', '10.00', currency='USD').order
        self.stripe = make_method('stripe', price_currency='USD', currency_factory=100, is_active=True)
        self.easypaisa = make_method('easypaisa', price_currency='USD', currency_factory=100, is_active=True)

    def change(self, code, user=None, version=None):
        return services.change_store_currency(code, version or Setting.current().version, user or self.admin)

    def test_relabels_prices_open_and_saved_baskets_and_methods(self):
        setting, summary = self.change('JPY')
        self.assertEqual(setting.currency, 'JPY')
        self.assertEqual(Setting.current().currency, 'JPY')
        self.assertEqual(set(StockRecord.objects.values_list('price_currency', flat=True)), {'JPY'})
        self.record.refresh_from_db()
        self.assertEqual(self.record.price, Decimal('10.00'))  # relabelled, not converted
        for line in (self.open_line, self.saved_line):
            line.refresh_from_db()
            self.assertEqual(line.price_currency, 'JPY')
        self.stripe.refresh_from_db()
        self.assertEqual((self.stripe.price_currency, self.stripe.currency_factory, self.stripe.is_active),
                         ('JPY', 1, True))
        self.assertEqual(summary['stockrecords'], 2)
        self.assertEqual(summary['basket_lines'], 2)
        self.assertEqual(summary['payment_methods'], 2)

    def test_frozen_baskets_and_orders_keep_their_currency(self):
        self.change('EUR')
        self.frozen_line.refresh_from_db()
        self.assertEqual(self.frozen_line.price_currency, 'USD')
        self.assertEqual(Order.objects.get(pk=self.order.pk).currency, 'USD')

    def test_unsupported_gateway_is_switched_off(self):
        _, summary = self.change('EUR')
        self.easypaisa.refresh_from_db()
        self.assertFalse(self.easypaisa.is_active)
        self.assertEqual(self.easypaisa.price_currency, 'EUR')
        self.assertEqual(summary['deactivated'], [self.easypaisa.pk])

    def test_keys_are_not_rewritten(self):
        self.change('EUR')
        self.assertEqual(PaymentMethod.objects.get(pk=self.stripe.pk).secret_key, 'sk_test_FAKE_0000abcd')

    def test_same_currency_changes_nothing(self):
        version = Setting.current().version
        with self.assertNoLogs('primzel.audit', level='INFO'):
            setting, summary = self.change('USD')
        self.assertIsNone(summary)
        self.assertEqual(Setting.current().version, version)

    def test_stale_version_is_a_conflict_and_changes_nothing(self):
        with self.assertRaises(services.StaleSettingsError):
            self.change('EUR', version='2000-01-01T00:00:00+00:00')
        self.assertEqual(Setting.current().currency, 'USD')
        self.assertEqual(set(StockRecord.objects.values_list('price_currency', flat=True)), {'USD'})

    def test_unknown_code_is_invalid(self):
        for code in ('XYZ', 'eur', '', None, 978):
            with self.subTest(code=code), self.assertRaises(InvalidData):
                self.change(code)

    def test_store_without_settings_must_save_first(self):
        with self.assertRaises(ActionError):
            services.change_store_currency('EUR', None, self.admin)

    def test_staff_who_are_not_superusers_are_refused(self):
        staff = make_user('acme-test-staff', staff=True)
        with self.assertLogs('primzel.audit', level='WARNING') as logs, self.assertRaises(PermissionDenied):
            self.change('EUR', user=staff)
        self.assertIn('action=currency_change outcome=denied user_id={}'.format(staff.pk), logs.output[0])
        with self.assertRaises(PermissionDenied):
            services.preview_currency_change('EUR', staff)
        self.assertEqual(Setting.current().currency, 'USD')

    def test_audit_line_has_codes_counts_and_ids_but_no_amounts(self):
        with self.assertLogs('primzel.audit', level='INFO') as logs:
            self.change('EUR')
        line = logs.output[-1]
        self.assertIn('action=currency_changed from=USD to=EUR stockrecords=2 basket_lines=2', line)
        self.assertIn('deactivated={}'.format(self.easypaisa.pk), line)
        self.assertIn('user_id={}'.format(self.admin.pk), line)
        self.assertNotIn('10.00', line)
        self.assertNotIn('sk_test', line)

    def test_preview_counts_and_changes_nothing(self):
        preview = services.preview_currency_change('EUR', self.admin)
        self.assertEqual(preview['stockrecords'], 2)
        self.assertEqual(preview['basket_lines'], 2)
        self.assertEqual(preview['payment_methods'], 2)
        self.assertEqual(preview['factor'], 100)
        self.assertEqual(preview['deactivated'], [{'id': self.easypaisa.pk, 'title': self.easypaisa.title}])
        self.assertEqual(Setting.current().currency, 'USD')
        self.easypaisa.refresh_from_db()
        self.assertTrue(self.easypaisa.is_active)

    def test_ordinary_settings_save_cannot_change_the_currency(self):
        services.save_settings({'version': Setting.current().version, 'store_name': 'ACME-TEST Renamed',
                                'currency': 'EUR'}, make_user('acme-test-editor', staff=True))
        self.assertEqual(Setting.current().currency, 'USD')
