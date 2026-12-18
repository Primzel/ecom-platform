"""Import PrestaShop catalogue products into the current tenant's Oscar catalogue.

Runs against whatever schema the database connection is set to; call it through
``manage.py tenant_command import_from_prestashop --schema=<schema>`` so it only
ever writes to that tenant.
"""
import logging
from itertools import islice

from django.core.files.base import ContentFile
from django.db import transaction
from django.utils.text import slugify
from oscar.apps.catalogue.categories import create_from_breadcrumbs
from oscar.core.loading import get_model

from apps.subscriptions.guards import LimitReached
from utils.prestashop.client import PrestaShopError
from utils.prestashop.mapping import BREADCRUMB_SEPARATOR

logger = logging.getLogger('primzel.logger')

Partner = get_model('partner', 'Partner')
Product = get_model('catalogue', 'Product')
ProductCategory = get_model('catalogue', 'ProductCategory')
ProductClass = get_model('catalogue', 'ProductClass')
ProductImage = get_model('catalogue', 'ProductImage')
StockRecord = get_model('partner', 'StockRecord')


class PrestaShopImporter:
    """Creates or updates one Oscar product (with a stock record) per PrestaShop product.

    Re-runs are idempotent: products are matched on UPC (PrestaShop reference, or
    ``PS-<id>``), fields, categories, price and stock are updated, and images are only
    downloaded for products that have none yet. Combinations (variants) are not imported.

    ``source`` is a ``sources.WebserviceSource`` or ``sources.AdminApiSource``.
    """

    def __init__(self, source, partner_name, product_class_name, currency,
                 import_images=True, limit=None, dry_run=False):
        self.source = source
        self.partner_name = partner_name
        self.product_class_name = product_class_name
        self.currency = currency
        self.import_images = import_images
        self.limit = limit
        self.dry_run = dry_run
        self.stats = {'created': 0, 'updated': 0, 'failed': 0, 'images': 0, 'image_errors': 0,
                      'skipped_limit': 0, 'skipped_category_limit': 0}

    def run(self):
        records = self.source.product_records()
        if self.limit:
            records = islice(records, self.limit)

        partner = product_class = None
        if not self.dry_run:
            partner, _ = Partner.objects.get_or_create(name=self.partner_name)
            product_class, _ = ProductClass.objects.get_or_create(
                name=self.product_class_name,
                defaults={'slug': slugify(self.product_class_name), 'requires_shipping': True, 'track_stock': True})

        for record in records:
            if self.dry_run:
                exists = Product.objects.filter(upc=record['upc']).exists()
                self.stats['updated' if exists else 'created'] += 1
                continue
            try:
                with transaction.atomic():
                    product, created = self._save_product(record, product_class, partner)
                self.stats['created' if created else 'updated'] += 1
            except LimitReached:
                # Soft block: the plan's product limit stops new products; updates keep applying.
                if not self.stats['skipped_limit']:
                    logger.warning('prestashop import: plan product limit reached; new products are skipped')
                self.stats['skipped_limit'] += 1
                continue
            except Exception:
                # One bad product must not abort the whole import.
                logger.exception('prestashop import: product %s (%s) failed', record['prestashop_id'], record['upc'])
                self.stats['failed'] += 1
                continue
            if self.import_images and not product.images.exists():
                self._save_images(product, record)

        logger.info('prestashop import finished: %s', self.stats)
        return self.stats

    def _save_product(self, record, product_class, partner):
        product = Product.objects.filter(upc=record['upc']).first()
        created = product is None
        if created:
            product = Product(upc=record['upc'], structure=Product.STANDALONE, product_class=product_class)
        product.title = record['title'] or record['upc']
        product.description = record['description']
        product.is_public = record['is_public']
        if created and record['slug']:
            product.slug = record['slug']
        product.save()

        for path in record['categories']:
            try:
                category = create_from_breadcrumbs(path, separator=BREADCRUMB_SEPARATOR.strip())
            except LimitReached:
                # The guard fires before any write, so the surrounding transaction stays healthy.
                self.stats['skipped_category_limit'] += 1
                continue
            ProductCategory.objects.get_or_create(product=product, category=category)

        if record['price'] is not None:
            StockRecord.objects.update_or_create(
                product=product, partner=partner,
                defaults={'partner_sku': record['upc'], 'price': record['price'], 'price_currency': self.currency,
                          'num_in_stock': record['num_in_stock']})
        return product, created

    def _save_images(self, product, record):
        for display_order, image_id in enumerate(record['image_ids']):
            try:
                content, extension = self.source.image(record, image_id)
            except PrestaShopError as error:
                logger.warning('prestashop import: image %s of product %s skipped: %s',
                               image_id, record['prestashop_id'], error)
                self.stats['image_errors'] += 1
                continue
            image = ProductImage(product=product, display_order=display_order, caption=product.title[:200])
            name = '{}-{}.{}'.format(slugify(record['upc']) or record['prestashop_id'], display_order + 1, extension)
            image.original.save(name, ContentFile(content), save=True)
            self.stats['images'] += 1
