"""Product slugs are transliterated from the title, so non-Latin titles can grow past the column (max 255) (#78)."""
from django.contrib.auth.models import Permission
from django.urls import reverse
from django_tenants.test.client import TenantClient
from oscar.core.loading import get_model

from apps.catalogue.tests.utils import TenantTestCase, apparel_class
from apps.dashboard.banners.tests.utils import TenantTestCase as DashboardTestCase, make_user

Product = get_model('catalogue', 'Product')
PRODUCT_PERMS = ['view_product', 'change_product', 'add_product', 'delete_product']

# 255 characters (the title's max length) that transliterate into a far longer slug.
LONG_UNICODE = ('ACME-TEST ' + '日本語 ' * 80 + 'العربية ' * 10)[:255]


class ProductSlugTests(TenantTestCase):
    def setUp(self):
        super().setUp()
        self.max_length = Product._meta.get_field('slug').max_length
        self.product_class = apparel_class()

    def assertFits(self, product):
        product.refresh_from_db()
        self.assertTrue(product.slug)
        self.assertLessEqual(len(product.slug), self.max_length)
        self.assertFalse(product.slug.endswith('-'))

    def test_product_model_is_the_fork(self):
        self.assertEqual(Product.__module__, 'apps.catalogue.models')

    def test_long_unicode_title_saves_with_a_slug_that_fits(self):
        self.assertEqual(len(LONG_UNICODE), 255)
        product = Product.objects.create(product_class=self.product_class, title=LONG_UNICODE)
        self.assertFits(product)
        self.assertTrue(product.get_absolute_url())

    def test_child_without_title_inherits_the_long_parent_title(self):
        parent = Product.objects.create(product_class=self.product_class, title=LONG_UNICODE,
                                        structure=Product.PARENT)
        child = Product.objects.create(parent=parent, structure=Product.CHILD)
        self.assertFits(child)

    def test_short_title_slug_is_unchanged(self):
        product = Product.objects.create(product_class=self.product_class, title='ACME-TEST Short title')
        self.assertEqual(product.slug, 'acme-test-short-title')

    def test_explicit_slug_is_kept(self):
        product = Product.objects.create(product_class=self.product_class, title=LONG_UNICODE,
                                         slug='acme-test-explicit')
        self.assertEqual(product.slug, 'acme-test-explicit')


def context_values(response):
    """Every (name, value) in a test response's template contexts."""
    for context in response.context or ():
        yield from (context.flatten() if hasattr(context, 'flatten') else context).items()


class DashboardProductCreateTests(DashboardTestCase):
    def test_long_unicode_title_with_blank_slug_redirects(self):
        product_class = apparel_class()
        client = TenantClient(self.tenant)
        staff = make_user('acme-test-staff', staff=True)
        # The product dashboard requires the catalogue model permissions on top of is_staff.
        staff.user_permissions.add(*Permission.objects.filter(
            content_type__app_label='catalogue', codename__in=PRODUCT_PERMS))
        client.force_login(staff)
        url = reverse('dashboard:catalogue-product-create', kwargs={'product_class_slug': product_class.slug})
        page = client.get(url)
        self.assertEqual(page.status_code, 200)
        data = {'title': LONG_UNICODE, 'slug': '', 'is_public': 'on', 'is_discountable': 'on',
                'structure': Product.STANDALONE}
        for key, value in context_values(page):
            if key.endswith('_formset') and hasattr(value, 'management_form'):
                # One category (required); no stock records, images or recommendations.
                data.update({value.prefix + '-TOTAL_FORMS': '0', value.prefix + '-INITIAL_FORMS': '0'})
            if key == 'category_formset':
                category = get_model('catalogue', 'Category').add_root(name='ACME-TEST Category')
                data.update({value.prefix + '-TOTAL_FORMS': '1', value.prefix + '-0-category': category.pk})
        response = client.post(url, data)
        errors = {k: (v.errors, getattr(v, 'non_form_errors', list)()) for k, v in context_values(response)
                  if k.endswith(('form', 'formset'))}
        self.assertEqual(response.status_code, 302, errors)
        product = Product.objects.get(title=LONG_UNICODE)
        self.assertLessEqual(len(product.slug), Product._meta.get_field('slug').max_length)
        self.assertEqual(client.get(product.get_absolute_url()).status_code, 200)
