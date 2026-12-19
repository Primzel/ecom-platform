import logging
import os
import urllib

from django.core.files import File
from django.core.files.temp import NamedTemporaryFile
from django.db import connection
from oscar.apps.catalogue.categories import create_from_breadcrumbs
from oscar.apps.catalogue.models import Product, ProductClass, slugify, AttributeOptionGroup, AttributeOption, \
    ProductAttribute, ProductImage, ProductCategory

from apps.subscriptions.guards import LimitReached, require_feature
from utils.wordpress.client import Client
from utils.wordpress.utils import stringify_breadcrumbs, format_oscar_friendly_breadcrumb_chain, get_categories, \
    oscar_friendly_products, get_products

logger = logging.getLogger('primzel.logger')


def import_categories_from_wordpress(*args, **kwargs):
    """
    The function is used to import categories from woocommerce host to current tenant.
    :param host: base url of woocommerce host.
    :param consumer_key: woocommerce consumer key
    :param consumer_secret: woocommerce consumer secret
    :return: stats dict: skipped_limit (products), skipped_category_limit (categories),
        skipped_category_links (product-to-category links not made because the category was not created).
    """

    missing = [name for name in ('host', 'consumer_key', 'consumer_secret') if not kwargs.get(name)]
    if missing:
        raise ValueError('Missing WooCommerce import arguments: {}'.format(', '.join(missing)))
    require_feature(connection.tenant, 'catalogue.import_woocommerce')
    host = kwargs['host']
    consumer_key = kwargs['consumer_key']
    consumer_secret = kwargs['consumer_secret']

    kwargs = dict(
        url=host,
        consumer_key=consumer_key,
        consumer_secret=consumer_secret
    )
    client = Client(**kwargs)
    categories = get_categories(client)
    chained_categories = format_oscar_friendly_breadcrumb_chain(categories)
    breadcrumbs_list = stringify_breadcrumbs(chained_categories)

    stats = {'skipped_limit': 0, 'skipped_category_limit': 0, 'skipped_category_links': 0}

    def create_category(breadcrumbs_list):
        for breadcrumb in breadcrumbs_list:
            try:
                create_from_breadcrumbs(breadcrumb)
            except LimitReached:
                # Keep going: later breadcrumbs that already exist (or share existing ancestors) still resolve.
                stats['skipped_category_limit'] += 1
                continue

    create_category(breadcrumbs_list)
    logger.info('category import completed from {wordpress_host}'.format(wordpress_host=host))
    woo_products = get_products(client=client)
    products = oscar_friendly_products(woo_products, categories)

    for product in products:
        upc = product['upc']
        if upc:
            product_class, t_created = ProductClass.objects.get_or_create(name=product['product_class'],
                                                                          slug=slugify(product['product_class']))
            try:
                oscar_product, p_created = Product.objects.get_or_create(upc=upc, product_class=product_class)
            except LimitReached:
                stats['skipped_limit'] += 1
                continue

            if t_created:
                product_class.requires_shipping = product['requires_shipping']
                product_class.track_stock = product['track_stock']
                product_class.save(update_fields=['requires_shipping', 'track_stock'])

            if p_created:
                oscar_product.title = product['title']
                oscar_product.description = product['description']
                for woo_option_group in product['attributes']:
                    option_group, opg_created = AttributeOptionGroup.objects.get_or_create(
                        name=woo_option_group['name'])
                    for woo_option in woo_option_group['options']:
                        AttributeOption.objects.get_or_create(group=option_group, option=woo_option)

                    try:
                        ProductAttribute.objects.get_or_create(
                            product_class=product_class, name=option_group.name, code=slugify(option_group.name),
                            type='option', option_group=option_group)
                    except Exception as e:
                        logger.error(e)
                oscar_product.product_class = product_class
                oscar_product.save()

                for woo_image in product['images']:
                    product_image = ProductImage()
                    img_temp = NamedTemporaryFile(delete=True)

                    img_temp.write(urllib.request.urlopen(woo_image['src']).read())
                    img_temp.flush()
                    product_image.caption = woo_image['alt']
                    product_image.product = oscar_product
                    product_image.original.save(os.path.basename(woo_image['src']), File(img_temp))

                    product_image.save()
            for breadcrumbs in product['categories']:
                try:
                    category_string = create_from_breadcrumbs(breadcrumbs)
                    ProductCategory.objects.update_or_create(product=oscar_product, category=category_string)
                except LimitReached:
                    stats['skipped_category_links'] += 1

        else:
            logger.info('missing sku value for product {permalink}'.format(permalink=product['permalink']))
            continue

    logger.info('woocommerce import finished; skipped at plan limit: %s', stats)
    return stats
