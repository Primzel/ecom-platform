from decimal import Decimal

from oscar.core.loading import get_class

from apps.catalogue.tests.utils import HOODIE, TenantTestCase, make_parent, make_standalone

Selector = get_class('partner.strategy', 'Selector')


class ParentPricingPolicyTests(TenantTestCase):
    def setUp(self):
        self.strategy = Selector().strategy()

    def test_parent_price_is_cheapest_available_child(self):
        # The out-of-stock black XL child is cheaper (20.00) but cannot be bought.
        parent = make_parent('ACME-TEST-HOODIE', HOODIE)
        info = self.strategy.fetch_for_parent(parent)
        self.assertTrue(info.price.exists)
        self.assertEqual(info.price.excl_tax, Decimal('30.00'))
        self.assertEqual(info.price.currency, 'GBP')

    def test_parent_price_unavailable_when_no_child_is_buyable(self):
        parent = make_parent('ACME-TEST-SOLDOUT', [('red', 'S', '10.00', 0), ('blue', 'M', '12.00', 0)])
        info = self.strategy.fetch_for_parent(parent)
        self.assertFalse(info.price.exists)
        self.assertFalse(info.availability.is_available_to_buy)

    def test_standalone_pricing_unchanged(self):
        product = make_standalone('ACME-TEST-STANDALONE', price='9.00')
        info = self.strategy.fetch_for_product(product)
        self.assertEqual(info.price.excl_tax, Decimal('9.00'))
