"""Product sources for the importer: the legacy Webservice and the PrestaShop 9 Admin API.

A source yields importer records (see ``mapping.to_product_record``) and downloads their
images, so ``PrestaShopImporter`` does not care which API the data came from.
"""
import logging

from utils.prestashop.client import PrestaShopError

from utils.prestashop.mapping import (admin_categories_as_webservice, admin_product_record, build_category_paths,
                                      stock_by_product, to_product_record)

logger = logging.getLogger('primzel.logger')


class WebserviceSource:
    """``<host>/api`` with a webservice key. ``language`` is a PrestaShop language id."""

    def __init__(self, client, language_id=1):
        self.client = client
        self.language_id = language_id

    def product_records(self):
        category_paths = build_category_paths(self.client.list('categories'), self.language_id)
        stock = stock_by_product(self.client.list('stock_availables', **{'filter[id_product_attribute]': '0'}))
        logger.info('prestashop webservice: %d categories, %d stock rows', len(category_paths), len(stock))
        for product in self.client.list('products'):
            yield to_product_record(product, category_paths, stock, self.language_id)

    def image(self, record, image_ref):
        return self.client.product_image(record['prestashop_id'], image_ref)


class AdminApiSource:
    """``<host>/admin-api`` with OAuth2 client credentials. ``locale`` is e.g. ``en-US``
    (default: the first language PrestaShop returns)."""

    def __init__(self, client, locale=None):
        self.client = client
        self.locale = locale

    def _category_paths(self):
        # The category list has no parent ids, so read each category's details. Some shops fail
        # (HTTP 500) on certain categories, e.g. the technical Root: skip those, don't abort.
        details, failed = [], []
        for category in self.client.list('categories'):
            try:
                details.append(self.client.get('categories/{}'.format(category['categoryId'])))
            except PrestaShopError as error:
                failed.append(category['categoryId'])
                logger.debug('prestashop admin-api: %s', error)
        if failed:
            logger.warning('prestashop admin-api: skipped %d categories the shop could not return (ids %s)',
                           len(failed), ', '.join(str(i) for i in failed[:20]))
        paths = build_category_paths(admin_categories_as_webservice(details, self.locale), self.locale)
        logger.info('prestashop admin-api: %d categories', len(paths))
        return paths

    def _image_urls(self, product_id):
        images = list(self.client.list('products/{}/images'.format(product_id), paginate=False))
        images.sort(key=lambda image: (not image.get('cover'), image.get('position') or 0))
        return [image['imageUrl'] for image in images if image.get('imageUrl')]

    def product_records(self):
        category_paths = self._category_paths()
        for item in self.client.list('products'):
            product_id = item['productId']
            detail = self.client.get('products/{}'.format(product_id))
            yield admin_product_record(detail, category_paths, self.locale, self._image_urls(product_id))

    def image(self, record, image_url):
        return self.client.download(image_url)
