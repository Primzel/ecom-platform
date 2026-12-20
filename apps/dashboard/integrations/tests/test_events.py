import json
from decimal import Decimal
from types import SimpleNamespace
from unittest import mock

from django.test import RequestFactory
from django.urls import resolve, reverse

from apps.dashboard.integrations import events, zones
from apps.dashboard.integrations.tests.utils import TenantTestCase, make_user
from apps.dashboard.configurable_menu.tests.utils import make_category, make_product

PII = ('acme-test-shopper', 'example.test', 'ACME-TEST Street', '555')


def price(amount='9.99', currency='USD'):
    return SimpleNamespace(exists=True, is_tax_known=True, incl_tax=Decimal(amount), excl_tax=Decimal(amount),
                           currency=currency)


class EventTests(TenantTestCase):
    def setUp(self):
        super().setUp()
        self.product = make_product('ACME-TEST Product')
        self.product.upc = 'ACME-TEST-001'
        self.product.save()
        self.product.categories.add(make_category('ACME-TEST Category'))
        self.shopper = make_user('acme-test-shopper')

    def request(self, path):
        request = RequestFactory().get(path)
        request.resolver_match = resolve(path)
        request.session = {}
        request.user = self.shopper
        request.strategy = mock.Mock()
        request.strategy.fetch_for_product.return_value = SimpleNamespace(price=price())
        return request

    def assert_allowed_keys(self, event):
        self.assertLessEqual(set(event), events.ALLOWED_EVENT_KEYS)
        self.assertLessEqual(set(event['ecommerce']), events.ALLOWED_ECOMMERCE_KEYS)
        for item in event['ecommerce']['items']:
            self.assertLessEqual(set(item), events.ALLOWED_ITEM_KEYS)
        text = json.dumps(event)
        for value in PII:
            self.assertNotIn(value, text)

    def test_view_item(self):
        request = self.request(reverse('catalogue:index'))
        event = events.view_item(request, self.product)
        self.assertEqual(event['event'], 'view_item')
        self.assertEqual(event['ecommerce']['items'][0],
                         {'item_id': 'ACME-TEST-001', 'item_name': 'ACME-TEST Product',
                          'item_category': 'ACME-TEST Category', 'price': '9.99', 'quantity': 1})
        self.assert_allowed_keys(event)

    def test_add_to_cart_is_queued_then_emitted_once(self):
        request = self.request(reverse('basket:summary'))
        request.POST = {'quantity': '3'}
        events.queue_add_to_cart(request, self.product)
        emitted = events.page_events(request, {}, zones.GENERAL)
        self.assertEqual([e['event'] for e in emitted], ['add_to_cart'])
        self.assertEqual(emitted[0]['ecommerce']['items'][0]['quantity'], 3)
        self.assertEqual(events.page_events(request, {}, zones.GENERAL), [])

    def test_queue_is_kept_on_payment_pages(self):
        request = self.request(reverse('basket:summary'))
        events.queue_add_to_cart(request, self.product)
        self.assertEqual(events.page_events(request, {}, zones.PAYMENT), [])
        self.assertEqual(len(request.session[events.SESSION_QUEUE]), 1)

    def test_purchase_once_per_order_and_no_pii(self):
        line = SimpleNamespace(upc='ACME-TEST-001', product_id=self.product.pk, title='ACME-TEST Product',
                               quantity=2, unit_price_incl_tax=Decimal('9.99'), category='')
        order = SimpleNamespace(number='ACME-TEST-100001', currency='USD', total_incl_tax=Decimal('24.98'),
                                total_excl_tax=Decimal('20.00'), shipping_incl_tax=Decimal('5.00'),
                                email='acme-test-shopper@example.test',
                                lines=SimpleNamespace(all=lambda: [line]))
        order.pk = 7
        request = self.request(reverse('checkout:thank-you'))
        request.session['checkout_order_id'] = 7
        first = events.page_events(request, {'order': order}, zones.CHECKOUT)
        self.assertEqual([e['event'] for e in first], ['purchase'])
        self.assertEqual(first[0]['ecommerce']['transaction_id'], events._transaction_id(order))
        self.assertNotIn('ACME-TEST-100001', json.dumps(first[0]))
        self.assertEqual(first[0]['ecommerce']['tax'], '4.98')
        self.assert_allowed_keys(first[0])
        self.assertEqual(events.page_events(request, {'order': order}, zones.CHECKOUT), [])

    def make_order(self, pk=7):
        line = SimpleNamespace(upc='ACME-TEST-001', product_id=self.product.pk, title='ACME-TEST Product',
                               quantity=1, unit_price_incl_tax=Decimal('9.99'), category='')
        return SimpleNamespace(pk=pk, number='ACME-TEST-100002', currency='USD', total_incl_tax=Decimal('9.99'),
                               total_excl_tax=Decimal('9.99'), shipping_incl_tax=Decimal('0.00'),
                               lines=SimpleNamespace(all=lambda: [line]))

    def test_no_purchase_for_an_order_this_session_did_not_place(self):
        order = self.make_order(pk=7)
        for session in ({}, {'checkout_order_id': 8}):
            request = self.request(reverse('checkout:thank-you'))
            request.GET = {'order_number': 'ACME-TEST-100002'}
            request.user.is_superuser = True  # a superuser may load any order on the thank-you page
            request.session = dict(session)
            self.assertEqual(events.page_events(request, {'order': order}, zones.CHECKOUT), [])
            self.assertNotIn(events.SESSION_PURCHASES, request.session)

    def test_begin_checkout_fires_once_per_basket(self):
        line = SimpleNamespace(product=self.product, unit_price_incl_tax=Decimal('9.99'), is_tax_known=True,
                               unit_price_excl_tax=Decimal('9.99'), quantity=2)
        basket = SimpleNamespace(id=5, is_empty=False, all_lines=lambda: [line], currency='USD',
                                 is_tax_known=True, total_incl_tax=Decimal('19.98'), total_excl_tax=Decimal('19.98'))
        request = self.request(reverse('checkout:shipping-address'))
        request.basket = basket
        first = events.page_events(request, {}, zones.CHECKOUT)
        self.assertEqual([e['event'] for e in first], ['begin_checkout'])
        self.assert_allowed_keys(first[0])
        self.assertEqual(events.page_events(request, {}, zones.CHECKOUT), [])
        basket.id = 6
        self.assertEqual(len(events.page_events(request, {}, zones.CHECKOUT)), 1)

    def test_builder_failure_is_logged_without_data_and_skipped(self):
        request = self.request(reverse('catalogue:detail', kwargs={'product_slug': 'acme-test', 'pk': self.product.pk}))
        request.strategy.fetch_for_product.side_effect = RuntimeError('ACME-TEST secret detail')
        with self.assertLogs('primzel.integrations', 'WARNING') as logs:
            self.assertEqual(events.page_events(request, {'product': self.product}, zones.GENERAL), [])
        self.assertIn('error=RuntimeError', logs.output[0])
        self.assertNotIn('secret detail', logs.output[0])

    def test_transaction_id_is_opaque_stable_and_per_store(self):
        order = self.make_order()
        order.number = '100042'  # shaped like a real number: 100000 + basket id 42
        first = events._transaction_id(order)
        self.assertEqual(first, events._transaction_id(order))
        self.assertEqual(len(first), 20)
        self.assertNotIn('100042', first)
        request = self.request(reverse('checkout:thank-you'))
        request.session['checkout_order_id'] = order.pk
        event = events.purchase(request, order)
        self.assertNotIn('100042', json.dumps(event))
        self.assertEqual(event['ecommerce']['transaction_id'], first)
        with mock.patch.object(events.connection, 'schema_name', 'acme-test-other'):
            self.assertNotEqual(events._transaction_id(order), first)
