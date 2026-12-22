import re
from collections import Counter

from django.test import override_settings
from django.urls import reverse
from django_tenants.test.client import TenantClient

from apps.catalogue.tests.utils import HOODIE, TSHIRT, TenantTestCase, make_parent, make_standalone

ID_RE = re.compile(r'\sid="([^"]+)"')


class EggsListingVariantCardTests(TenantTestCase):
    """The eggs catalogue listing renders one card per product, with isolated variant controls."""

    def setUp(self):
        # Pages use {% static %}; the S3 manifest storage has no manifest in tests.
        storages = override_settings(STORAGES={
            'default': {'BACKEND': 'django.core.files.storage.FileSystemStorage'},
            'staticfiles': {'BACKEND': 'django.contrib.staticfiles.storage.StaticFilesStorage'},
        })
        storages.enable()
        self.addCleanup(storages.disable)
        self.client = TenantClient(self.tenant)
        self.tshirt = make_parent('ACME-TEST-TSHIRT', TSHIRT)
        self.hoodie = make_parent('ACME-TEST-HOODIE', HOODIE)
        self.soldout = make_parent('ACME-TEST-SOLDOUT', [('red', 'S', '10.00', 0)])
        make_standalone('ACME-TEST-STANDALONE')
        make_standalone('ACME-TEST-STANDALONE-2')

    def get_listing(self):
        response = self.client.get(reverse('catalogue:index'))
        self.assertEqual(response.status_code, 200)
        return response.content.decode()

    def test_child_variants_are_not_listed_as_cards(self):
        html = self.get_listing()
        self.assertIn('ACME-TEST-TSHIRT', html)
        self.assertNotIn('ACME-TEST-TSHIRT red S', html)
        self.assertNotIn('ACME-TEST-HOODIE blue L', html)

    def test_dom_ids_are_unique(self):
        duplicates = [i for i, n in Counter(ID_RE.findall(self.get_listing())).items() if n > 1]
        self.assertEqual(duplicates, [])

    def test_parent_cards_show_from_price_of_available_children(self):
        html = self.get_listing()
        self.assertIn('From £10.00', html)  # t-shirt: 10.00-15.00
        self.assertIn('From £30.00', html)  # hoodie: the cheaper black XL is out of stock
        self.assertNotIn('£20.00', html)

    def test_sold_out_parent_has_disabled_add_to_cart(self):
        html = self.get_listing()
        card = html[html.index('basket-form-product-{}"'.format(self.soldout.pk)):]
        card = card[:card.index('Quick view')]
        self.assertIn('Out of stock', card)
        self.assertRegex(card, r'<button[^>]*disabled')

    def test_variant_form_is_wired_for_the_basket_script(self):
        html = self.get_listing()
        form = re.search(r'<form[^>]*id="basket-form-product-{}"[^>]*>'.format(self.tshirt.pk), html).group(0)
        self.assertIn('data-variant-form', form)
        self.assertIn('data-add-url-template="/basket/add/0/"', form)
        self.assertNotIn('onsubmit', form)
        self.assertIn('data-variant-attr="Color"', html)
        self.assertIn('id="card-{}-variants"'.format(self.tshirt.pk), html)
