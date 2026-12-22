"""Factories for catalogue variant tests. All data is obviously fake (ACME-TEST)."""
from decimal import Decimal

from oscar.core.loading import get_model

from apps.dashboard.configurable_menu.tests.utils import TenantTestCase as BaseTenantTestCase

Partner = get_model('partner', 'Partner')
Product = get_model('catalogue', 'Product')
ProductAttribute = get_model('catalogue', 'ProductAttribute')
ProductAttributeValue = get_model('catalogue', 'ProductAttributeValue')
ProductClass = get_model('catalogue', 'ProductClass')
StockRecord = get_model('partner', 'StockRecord')


class TenantTestCase(BaseTenantTestCase):
    """Tenant test case whose storefront uses the eggs template."""

    @classmethod
    def setup_tenant(cls, tenant):
        super().setup_tenant(tenant)
        tenant.template_dir_name = 'eggs'


def apparel_class():
    product_class, _ = ProductClass.objects.get_or_create(
        name='ACME-TEST Apparel', defaults={'track_stock': True})
    for code, name in (('color', 'Color'), ('size', 'Size')):
        ProductAttribute.objects.get_or_create(
            product_class=product_class, code=code, defaults={'name': name, 'type': 'text'})
    return product_class


def partner():
    return Partner.objects.get_or_create(name='ACME-TEST Partner')[0]


def make_standalone(title='ACME-TEST-STANDALONE', price='9.00', stock=5, is_public=True):
    product = Product.objects.create(product_class=apparel_class(), title=title, is_public=is_public)
    StockRecord.objects.create(product=product, partner=partner(), partner_sku=title, price=Decimal(price),
                               price_currency='GBP', num_in_stock=stock)
    return product


def make_parent(title, variants):
    """variants: iterable of (color, size, price, num_in_stock)."""
    product_class = apparel_class()
    attributes = {a.code: a for a in product_class.attributes.all()}
    parent = Product.objects.create(product_class=product_class, title=title, structure=Product.PARENT)
    for color, size, price, stock in variants:
        child_title = '{} {} {}'.format(title, color, size)
        child = Product.objects.create(parent=parent, title=child_title, structure=Product.CHILD)
        ProductAttributeValue.objects.create(product=child, attribute=attributes['color'], value_text=color)
        ProductAttributeValue.objects.create(product=child, attribute=attributes['size'], value_text=size)
        StockRecord.objects.create(product=child, partner=partner(), partner_sku=child_title.replace(' ', '-'),
                                   price=Decimal(price), price_currency='GBP', num_in_stock=stock)
    return parent


HOODIE = [('red', 'M', '30.00', 5), ('blue', 'L', '35.00', 5), ('black', 'XL', '20.00', 0)]
TSHIRT = [('red', 'S', '10.00', 5), ('blue', 'M', '12.50', 5), ('green', 'L', '15.00', 5)]
