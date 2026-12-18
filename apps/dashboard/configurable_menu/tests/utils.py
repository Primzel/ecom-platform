"""Factories for configurable_menu tests. All data is obviously fake (ACME-TEST)."""
import datetime

from django.contrib.auth import get_user_model
from django.contrib.auth.models import Permission
from django_tenants.test.cases import TenantTestCase as BaseTenantTestCase
from oscar.core.loading import get_model

Menu = get_model('configurable_menu', 'PartnerConfigurableMenu')
MenuItem = get_model('configurable_menu', 'PartnerConfigurableMenuItem')
Category = get_model('catalogue', 'Category')
Product = get_model('catalogue', 'Product')
ProductClass = get_model('catalogue', 'ProductClass')
FlatPage = get_model('flatpages', 'FlatPage')


class TenantTestCase(BaseTenantTestCase):
    """django-tenants test case with the tenant fields this project requires."""

    @classmethod
    def setup_tenant(cls, tenant):
        tenant.name = 'ACME-TEST'
        tenant.paid_until = datetime.date(2099, 1, 1)
        tenant.on_trial = False

    @classmethod
    def setUpClass(cls):
        super().setUpClass()
        from apps.subscriptions.testing import put_on_unlimited_tier
        put_on_unlimited_tier(cls.tenant)


def make_menu(title='ACME-TEST Menu', primary=False):
    return Menu.objects.create(title=title, is_primary=primary)


def make_category(name='ACME-TEST Category', parent=None, is_public=True):
    if parent is not None:
        return parent.add_child(name=name, is_public=is_public)
    return Category.add_root(name=name, is_public=is_public)


def make_product(title='ACME-TEST Product', is_public=True):
    product_class, _ = ProductClass.objects.get_or_create(name='ACME-TEST Class')
    return Product.objects.create(product_class=product_class, title=title, is_public=is_public)


def make_page(title='ACME-TEST Page', url='/acme-test-page/'):
    return FlatPage.objects.create(title=title, url=url)


def make_item(menu, name='ACME-TEST Item', parent=None, **fields):
    fields.setdefault('link_type', 'url')
    fields.setdefault('link_url', '/acme-test/')
    if parent is not None:
        return parent.add_child(name=name, patner_menu=menu, **fields)
    return MenuItem.add_root(name=name, patner_menu=menu, **fields)


def make_user(username, staff=False, partner_dashboard=False):
    user = get_user_model().objects.create_user(
        username=username, email='{}@example.test'.format(username), password=None)
    user.is_staff = staff
    user.save()
    if partner_dashboard:
        user.user_permissions.add(
            Permission.objects.get(codename='dashboard_access', content_type__app_label='partner'))
    return user
