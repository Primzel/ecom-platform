from io import StringIO
from unittest import mock

from django.core.management import CommandError, call_command
from oscar.core.loading import get_model

from apps.subscriptions.guards import FeatureDisabled
from apps.subscriptions.tests.utils import SubscriptionTestCase, make_tier, set_value, subscribe
from celery_tasks.wordpress_import_tasks import import_categories_from_wordpress
from utils.prestashop.importer import PrestaShopImporter

Product = get_model('catalogue', 'Product')
Category = get_model('catalogue', 'Category')


class FakeSource:
    def __init__(self, n, categories=None, start=0):
        self.n = n
        self.categories = categories or []
        self.start = start

    def product_records(self):
        for i in range(self.start, self.start + self.n):
            yield {'prestashop_id': i, 'upc': 'ACME-TEST-{:03d}'.format(i), 'title': 'ACME-TEST {}'.format(i),
                   'description': '', 'is_public': True, 'slug': '', 'categories': self.categories, 'price': None,
                   'num_in_stock': 0, 'image_ids': []}


def woo_product(i, categories=()):
    return {'upc': 'ACME-TEST-SKU-{:03d}'.format(i), 'product_class': 'ACME-TEST Class', 'requires_shipping': True,
            'track_stock': True, 'title': 'ACME-TEST {}'.format(i), 'description': '', 'attributes': [],
            'images': [], 'categories': list(categories), 'permalink': 'https://shop.example.test/{}'.format(i)}


CREDENTIALS = {'host': 'https://shop.example.test', 'consumer_key': 'ck_ACME-TEST', 'consumer_secret': 'cs_ACME-TEST'}


class ImporterTests(SubscriptionTestCase):
    def setUp(self):
        super().setUp()
        self.tier = make_tier()
        set_value(self.tier, 'catalogue.max_products', limit=2)
        subscribe(self.tenant, self.tier)

    def run_prestashop(self, source):
        return PrestaShopImporter(source, 'ACME-TEST Partner', 'ACME-TEST Class', 'USD', import_images=False).run()

    def run_woo(self, products):
        with mock.patch('celery_tasks.wordpress_import_tasks.Client'), \
                mock.patch('celery_tasks.wordpress_import_tasks.get_categories', return_value=[]), \
                mock.patch('celery_tasks.wordpress_import_tasks.get_products', return_value=[]), \
                mock.patch('celery_tasks.wordpress_import_tasks.oscar_friendly_products', return_value=products):
            import_categories_from_wordpress(**CREDENTIALS)

    def test_prestashop_command_refused_without_feature(self):
        with self.assertRaisesMessage(CommandError, 'not included in this store'):
            call_command('import_from_prestashop', 'https://shop.example.test', '--ws-key', 'acme-test',
                         stdout=StringIO())

    def test_woocommerce_command_refused_without_feature(self):
        with self.assertRaisesMessage(CommandError, 'not included in this store'):
            call_command('import_from_woocommerce', 'https://shop.example.test', 'acme-test', 'acme-test',
                         stdout=StringIO())

    def test_woocommerce_function_refused_without_feature(self):
        with self.assertRaises(FeatureDisabled):
            self.run_woo([])

    def test_prestashop_importer_stops_creating_at_limit(self):
        stats = self.run_prestashop(FakeSource(5))
        self.assertEqual(stats['created'], 2)
        self.assertEqual(stats['skipped_limit'], 3)
        self.assertEqual(stats['failed'], 0)
        self.assertEqual(Product.objects.count(), 2)

    def test_prestashop_updates_existing_products_at_limit(self):
        self.run_prestashop(FakeSource(2))
        stats = self.run_prestashop(FakeSource(4))
        self.assertEqual(stats['updated'], 2)
        self.assertEqual(stats['created'], 0)
        self.assertEqual(stats['skipped_limit'], 2)
        self.assertEqual(Product.objects.count(), 2)

    def test_prestashop_category_limit_skips_category_not_product(self):
        set_value(self.tier, 'catalogue.max_categories', limit=1)
        from apps.subscriptions import resolver
        resolver.invalidate_tenant(self.tenant)
        stats = self.run_prestashop(FakeSource(1, categories=['ACME-TEST A > ACME-TEST B']))
        self.assertEqual(stats['created'], 1)
        self.assertEqual(stats['failed'], 0)
        self.assertEqual(stats['skipped_category_limit'], 1)
        self.assertEqual(Product.objects.count(), 1)
        self.assertEqual(Category.objects.count(), 1)

    def test_woocommerce_import_soft_blocks_at_product_limit(self):
        set_value(self.tier, 'catalogue.import_woocommerce', enabled=True)
        self.run_woo([woo_product(i) for i in range(4)])
        self.assertEqual(Product.objects.count(), 2)

    def test_woocommerce_import_soft_blocks_at_category_limit(self):
        set_value(self.tier, 'catalogue.import_woocommerce', enabled=True)
        set_value(self.tier, 'catalogue.max_categories', limit=1)
        from apps.subscriptions import resolver
        resolver.invalidate_tenant(self.tenant)
        self.run_woo([woo_product(0, ['ACME-TEST A > ACME-TEST B']), woo_product(1)])
        self.assertEqual(Product.objects.count(), 2)
        self.assertEqual(Category.objects.count(), 1)
