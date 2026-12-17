import datetime
import shutil
import tempfile
from decimal import Decimal

from django.test import override_settings
from django_tenants.test.cases import TenantTestCase
from oscar.core.loading import get_model

from utils.prestashop.importer import PrestaShopImporter
from utils.prestashop.sources import WebserviceSource
from utils.prestashop.client import PrestaShopError

Product = get_model('catalogue', 'Product')
ProductImage = get_model('catalogue', 'ProductImage')
StockRecord = get_model('partner', 'StockRecord')

# 1x1 transparent PNG.
PNG = (b'\x89PNG\r\n\x1a\n\x00\x00\x00\rIHDR\x00\x00\x00\x01\x00\x00\x00\x01\x08\x06\x00\x00\x00\x1f\x15\xc4\x89'
       b'\x00\x00\x00\rIDATx\x9cc\xf8\x0f\x00\x00\x01\x01\x00\x05\x18\xd8N\x00\x00\x00\x00IEND\xaeB`\x82')

CATEGORIES = [
    {'id': 1, 'id_parent': '0', 'is_root_category': '0', 'name': 'Root'},
    {'id': 2, 'id_parent': '1', 'is_root_category': '1', 'name': 'Home'},
    {'id': 3, 'id_parent': '2', 'is_root_category': '0', 'name': [{'id': '1', 'value': 'Clothes'}]},
    {'id': 4, 'id_parent': '3', 'is_root_category': '0', 'name': [{'id': '1', 'value': 'Shirts'}]},
]


def ps_product(product_id, reference, price='10.000000', **overrides):
    product = {
        'id': product_id, 'reference': reference, 'price': price, 'active': '1', 'is_virtual': '0',
        'name': [{'id': '1', 'value': 'Product {}'.format(reference)}],
        'description': [{'id': '1', 'value': '<p>desc</p>'}],
        'link_rewrite': [{'id': '1', 'value': 'product-{}'.format(product_id)}],
        'associations': {'categories': [{'id': '4'}], 'images': [{'id': '1{}'.format(product_id)}]},
    }
    product.update(overrides)
    return product


class FakeClient:
    def __init__(self, products, stock, broken_images=()):
        self.products = products
        self.stock = stock
        self.broken_images = set(broken_images)
        self.image_calls = 0

    def list(self, resource, **filters):
        if resource == 'categories':
            return iter(CATEGORIES)
        if resource == 'products':
            return iter(self.products)
        if resource == 'stock_availables':
            return iter([{'id_product': str(pid), 'id_product_attribute': '0', 'quantity': str(qty)}
                         for pid, qty in self.stock.items()])
        raise AssertionError(resource)

    def product_image(self, product_id, image_id):
        self.image_calls += 1
        if product_id in self.broken_images:
            raise PrestaShopError('GET image failed with HTTP 404')
        return PNG, 'png'


class ImporterTests(TenantTestCase):
    @classmethod
    def setup_tenant(cls, tenant):
        tenant.name = 'ACME-TEST'
        tenant.paid_until = datetime.date(2099, 1, 1)
        tenant.on_trial = False

    def setUp(self):
        super().setUp()
        self.media_root = tempfile.mkdtemp()
        storage = override_settings(
            MEDIA_ROOT=self.media_root,
            STORAGES={
                'default': {'BACKEND': 'django.core.files.storage.FileSystemStorage'},
                'staticfiles': {'BACKEND': 'django.contrib.staticfiles.storage.StaticFilesStorage'},
            },
        )
        storage.enable()
        self.addCleanup(storage.disable)
        self.addCleanup(shutil.rmtree, self.media_root, ignore_errors=True)

    def run_import(self, client, **kwargs):
        options = dict(partner_name='ACME-TEST Partner', product_class_name='ACME-TEST Class', currency='USD')
        options.update(kwargs)
        return PrestaShopImporter(WebserviceSource(client, language_id=1), **options).run()

    def test_first_import_creates_products_stock_categories_and_images(self):
        client = FakeClient([ps_product(1, 'ACME-TEST-001', '19.990000'), ps_product(2, '')], stock={1: 5, 2: 0})

        stats = self.run_import(client)

        self.assertEqual(stats['created'], 2)
        self.assertEqual(stats['images'], 2)
        product = Product.objects.get(upc='ACME-TEST-001')
        self.assertEqual(product.title, 'Product ACME-TEST-001')
        self.assertEqual(product.product_class.name, 'ACME-TEST Class')
        self.assertEqual([c.full_name for c in product.categories.all()], ['Clothes > Shirts'])
        record = StockRecord.objects.get(product=product)
        self.assertEqual((record.price, record.num_in_stock, record.price_currency), (Decimal('19.99'), 5, 'USD'))
        self.assertEqual(record.partner.name, 'ACME-TEST Partner')
        self.assertEqual(product.images.count(), 1)
        self.assertTrue(Product.objects.filter(upc='PS-2').exists())

    def test_rerun_updates_without_duplicating(self):
        self.run_import(FakeClient([ps_product(1, 'ACME-TEST-001', '19.990000')], stock={1: 5}))
        client = FakeClient([ps_product(1, 'ACME-TEST-001', '24.500000', active='0')], stock={1: 2})

        stats = self.run_import(client)

        self.assertEqual((stats['created'], stats['updated']), (0, 1))
        self.assertEqual(Product.objects.filter(upc='ACME-TEST-001').count(), 1)
        product = Product.objects.get(upc='ACME-TEST-001')
        self.assertFalse(product.is_public)
        self.assertEqual(product.categories.count(), 1)
        record = StockRecord.objects.get(product=product)
        self.assertEqual((record.price, record.num_in_stock), (Decimal('24.50'), 2))
        self.assertEqual(ProductImage.objects.filter(product=product).count(), 1)
        self.assertEqual(client.image_calls, 0)

    def test_dry_run_writes_nothing(self):
        client = FakeClient([ps_product(1, 'ACME-TEST-001')], stock={1: 5})

        stats = self.run_import(client, dry_run=True)

        self.assertEqual(stats['created'], 1)
        self.assertFalse(Product.objects.exists())
        self.assertEqual(client.image_calls, 0)

    def test_failed_image_does_not_block_other_products(self):
        client = FakeClient([ps_product(1, 'ACME-TEST-001'), ps_product(2, 'ACME-TEST-002')], stock={},
                            broken_images=[1])

        stats = self.run_import(client)

        self.assertEqual(stats['created'], 2)
        self.assertEqual(stats['image_errors'], 1)
        self.assertEqual(Product.objects.get(upc='ACME-TEST-001').images.count(), 0)
        self.assertEqual(Product.objects.get(upc='ACME-TEST-002').images.count(), 1)

    def test_skip_images_and_limit(self):
        client = FakeClient([ps_product(1, 'ACME-TEST-001'), ps_product(2, 'ACME-TEST-002')], stock={})

        stats = self.run_import(client, import_images=False, limit=1)

        self.assertEqual(stats['created'], 1)
        self.assertEqual(Product.objects.count(), 1)
        self.assertEqual(client.image_calls, 0)
