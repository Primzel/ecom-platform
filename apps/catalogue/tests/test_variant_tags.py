from decimal import Decimal

from django.db import connection
from django.test.utils import CaptureQueriesContext
from oscar.core.loading import get_class

from apps.catalogue.templatetags.primzel_tags import get_variant_info
from apps.catalogue.tests.utils import HOODIE, TSHIRT, TenantTestCase, make_parent

Selector = get_class('partner.strategy', 'Selector')


class VariantInfoTests(TenantTestCase):
    def setUp(self):
        self.strategy = Selector().strategy()

    def child(self, parent, color):
        return parent.children.get(attribute_values__value_text=color)

    def test_descriptors_skip_children_that_cannot_be_bought(self):
        parent = make_parent('ACME-TEST-HOODIE', HOODIE)
        info = get_variant_info(parent, self.strategy)
        descriptors = dict((name, dict(values)) for name, values in info['descriptors'])
        self.assertEqual(sorted(descriptors), ['Color', 'Size'])
        self.assertEqual(list(descriptors['Color']), ['red', 'blue'])
        self.assertEqual(descriptors['Color']['red'], [self.child(parent, 'red').pk])
        self.assertNotIn('XL', descriptors['Size'])

    def test_variant_prices_and_range(self):
        parent = make_parent('ACME-TEST-TSHIRT', TSHIRT)
        info = get_variant_info(parent, self.strategy)
        red = self.child(parent, 'red')
        self.assertEqual(info['variants'][str(red.pk)], {'price': '£10.00', 'available': True})
        self.assertEqual(info['price_range'], {'min': Decimal('10.00'), 'max': Decimal('15.00'), 'currency': 'GBP'})
        self.assertTrue(info['any_available'])

    def test_sold_out_parent_has_no_range(self):
        parent = make_parent('ACME-TEST-SOLDOUT', [('red', 'S', '10.00', 0)])
        info = get_variant_info(parent, self.strategy)
        self.assertFalse(info['any_available'])
        self.assertIsNone(info['price_range'])
        self.assertEqual(info['descriptors'], [])

    def test_query_count_does_not_grow_with_children(self):
        small = make_parent('ACME-TEST-SMALL', TSHIRT[:2])
        large = make_parent('ACME-TEST-LARGE', TSHIRT + HOODIE)

        def count(parent):
            parent = type(parent).objects.get(pk=parent.pk)
            with CaptureQueriesContext(connection) as ctx:
                get_variant_info(parent, self.strategy)
            return len(ctx.captured_queries)

        self.assertEqual(count(small), count(large))
