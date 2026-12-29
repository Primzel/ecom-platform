"""Store currency helpers and the Setting.currency backfill. All data is obviously fake (ACME-TEST)."""
import importlib
from decimal import Decimal

from django.apps import apps as django_apps
from django.core.exceptions import ValidationError
from django.test import SimpleTestCase, override_settings
from oscar.core.loading import get_model

from apps.dashboard.settings import currency
from apps.dashboard.settings.models import Setting
from apps.dashboard.settings.tests.utils import TenantTestCase, make_setting

backfill = importlib.import_module('apps.dashboard.settings.migrations.0011_setting_currency').backfill_currency
Partner = get_model('partner', 'Partner')
StockRecord = get_model('partner', 'StockRecord')


class HelperTests(SimpleTestCase):
    def test_factors_follow_iso_minor_units(self):
        self.assertEqual(currency.currency_factor('USD'), 100)
        self.assertEqual(currency.currency_factor('JPY'), 1)
        self.assertEqual(currency.currency_factor('KWD'), 1000)

    def test_only_current_tender_is_available(self):
        codes = currency.available_currencies()
        self.assertIn('USD', codes)
        self.assertIn('PKR', codes)
        self.assertNotIn('DEM', codes)  # historic
        self.assertNotIn('XYZ', codes)
        self.assertEqual(list(codes), sorted(codes))

    def test_validator_refuses_unknown_and_non_text(self):
        currency.validate_currency('EUR')
        for value in ('XYZ', 'usd', '', None, 840):
            with self.subTest(value=value), self.assertRaises(ValidationError):
                currency.validate_currency(value)


class StoreCurrencyTests(TenantTestCase):
    @override_settings(OSCAR_DEFAULT_CURRENCY='GBP')
    def test_platform_default_before_settings_are_saved(self):
        self.assertEqual(currency.store_currency(), 'GBP')

    def test_saved_setting_wins(self):
        make_setting(currency='JPY')
        self.assertEqual(currency.store_currency(), 'JPY')


def make_stockrecord(code, sku='ACME-TEST-001'):
    from apps.dashboard.configurable_menu.tests.utils import make_product
    partner, _ = Partner.objects.get_or_create(name='ACME-TEST Partner')
    return StockRecord.objects.create(product=make_product(title=sku), partner=partner, partner_sku=sku,
                                      price=Decimal('10.00'), price_currency=code)


@override_settings(OSCAR_DEFAULT_CURRENCY='GBP')
class BackfillTests(TenantTestCase):
    def run_backfill(self):
        backfill(django_apps, None)
        return Setting.current().currency

    def test_single_currency_in_use_is_kept(self):
        make_setting(currency='GBP')
        make_stockrecord('PKR', 'ACME-TEST-001')
        make_stockrecord('PKR', 'ACME-TEST-002')
        self.assertEqual(self.run_backfill(), 'PKR')

    def test_mixed_currencies_fall_back_to_the_default(self):
        make_setting(currency='JPY')
        make_stockrecord('PKR', 'ACME-TEST-001')
        make_stockrecord('USD', 'ACME-TEST-002')
        self.assertEqual(self.run_backfill(), 'GBP')

    def test_no_prices_fall_back_to_the_default(self):
        make_setting(currency='JPY')
        self.assertEqual(self.run_backfill(), 'GBP')

    def test_unknown_code_in_use_falls_back_to_the_default(self):
        make_setting(currency='JPY')
        make_stockrecord('XYZ')
        self.assertEqual(self.run_backfill(), 'GBP')
