"""#68: shipping methods restricted to countries are only offered for those countries."""
from decimal import Decimal as D
from unittest import mock

from oscar.core.loading import get_class, get_model

from apps.dashboard.banners.tests.utils import TenantTestCase
from apps.shipping.repository import Repository

Country = get_model('address', 'Country')
OrderAndItemCharges = get_model('shipping', 'OrderAndItemCharges')
ShippingAddress = get_model('order', 'ShippingAddress')
CheckoutSessionMixin = get_class('checkout.session', 'CheckoutSessionMixin')


def country(code, name):
    return Country.objects.get_or_create(iso_3166_1_a2=code, defaults={'name': name, 'printable_name': name})[0]


class ShippingCountryTests(TenantTestCase):
    def setUp(self):
        super().setUp()
        self.gb = country('GB', 'ACME-TEST United Kingdom')
        self.us = country('US', 'ACME-TEST United States')
        self.de = country('DE', 'ACME-TEST Germany')
        self.domestic = OrderAndItemCharges.objects.create(code='acme-test-domestic', name='ACME-TEST Domestic',
                                                           price_per_order=D('3.00'))
        self.domestic.countries.set([self.gb])
        self.intl = OrderAndItemCharges.objects.create(code='acme-test-intl', name='ACME-TEST International',
                                                       price_per_order=D('15.00'))
        self.intl.countries.set([self.us, self.de])
        self.anywhere = OrderAndItemCharges.objects.create(code='acme-test-anywhere', name='ACME-TEST Anywhere',
                                                           price_per_order=D('9.00'))
        self.basket = mock.Mock(is_shipping_required=lambda: True, has_shipping_discounts=False)

    def codes(self, shipping_addr=None):
        return sorted(m.code for m in Repository().get_shipping_methods(self.basket, shipping_addr=shipping_addr))

    def address(self, country):
        return ShippingAddress(first_name='ACME-TEST', last_name='Customer', line1='1 Test Street',
                               postcode='T1 1ST', country=country)

    def test_uk_address_gets_domestic_and_unrestricted_methods_only(self):
        self.assertEqual(self.codes(self.address(self.gb)), ['acme-test-anywhere', 'acme-test-domestic'])

    def test_us_address_gets_international_and_unrestricted_methods(self):
        self.assertEqual(self.codes(self.address(self.us)), ['acme-test-anywhere', 'acme-test-intl'])

    def test_no_address_offers_every_method(self):
        self.assertEqual(self.codes(), ['acme-test-anywhere', 'acme-test-domestic', 'acme-test-intl'])

    def test_method_with_several_countries_is_listed_once(self):
        self.intl.countries.add(self.gb)
        self.assertEqual(self.codes(self.address(self.gb)),
                         ['acme-test-anywhere', 'acme-test-domestic', 'acme-test-intl'])

    def test_country_without_methods_gets_only_unrestricted(self):
        fr = country('FR', 'ACME-TEST France')
        self.assertEqual(self.codes(self.address(fr)), ['acme-test-anywhere'])

    def test_checkout_rejects_a_method_code_not_valid_for_the_address(self):
        """A posted or stored code for another country's method is not accepted at checkout."""
        view = CheckoutSessionMixin()
        view.request = mock.Mock()
        view.checkout_session = mock.Mock(shipping_method_code=lambda basket: 'acme-test-intl')
        self.assertIsNone(view.get_shipping_method(self.basket, shipping_address=self.address(self.gb)))
        view.checkout_session = mock.Mock(shipping_method_code=lambda basket: 'acme-test-domestic')
        self.assertEqual(view.get_shipping_method(self.basket, shipping_address=self.address(self.gb)).code,
                         'acme-test-domestic')
