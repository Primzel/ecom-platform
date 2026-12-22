"""#71: standalone products that can't be bought say so on cards and on the detail page."""
from django.test import override_settings
from django.urls import reverse
from django_tenants.test.client import TenantClient
from oscar.core.loading import get_model

from apps.catalogue.tests.utils import TenantTestCase, make_standalone

StockRecord = get_model('partner', 'StockRecord')


class EggsStockLabelTests(TenantTestCase):
    def setUp(self):
        storages = override_settings(STORAGES={
            'default': {'BACKEND': 'django.core.files.storage.FileSystemStorage'},
            'staticfiles': {'BACKEND': 'django.contrib.staticfiles.storage.StaticFilesStorage'},
        })
        storages.enable()
        self.addCleanup(storages.disable)
        self.client = TenantClient(self.tenant)
        self.in_stock = make_standalone('ACME-TEST-IN-STOCK', price='6.00', stock=5)
        self.out = make_standalone('ACME-TEST-STOCK-OUT', price='6.00', stock=0)
        self.allocated = make_standalone('ACME-TEST-ALLOC', price='6.00', stock=3)
        StockRecord.objects.filter(product=self.allocated).update(num_allocated=3)
        self.no_price = make_standalone('ACME-TEST-NO-PRICE', price='6.00', stock=5)
        StockRecord.objects.filter(product=self.no_price).update(price=None)

    def card(self, html, product):
        start = html.index('basket-form-product-{}"'.format(product.pk)) if 'basket-form-product-{}"'.format(
            product.pk) in html else html.index('/{}_{}/'.format(product.slug, product.pk))
        card = html[start:]
        return card[:card.index('Quick view')]

    def listing(self):
        response = self.client.get(reverse('catalogue:index'))
        self.assertEqual(response.status_code, 200)
        return response.content.decode()

    def test_unavailable_standalone_cards_say_out_of_stock(self):
        html = self.listing()
        for product in (self.out, self.allocated):
            with self.subTest(product=product.title):
                card = self.card(html, product)
                self.assertIn('Out of stock', card)
                self.assertNotIn('£6.00', card)
                self.assertRegex(card, r"(?s)<button[^>]*disabled[^>]*>(?:(?!</button>).)*Out of stock")

    def test_available_card_keeps_price_and_add_to_cart(self):
        card = self.card(self.listing(), self.in_stock)
        self.assertIn('£6.00', card)
        self.assertIn('Add to Cart', card)
        self.assertNotIn('Out of stock', card)

    def test_product_without_price_says_unavailable(self):
        card = self.card(self.listing(), self.no_price)
        self.assertIn('Unavailable', card)
        # Oscar counts an unpriced stock record as available; it must still not be addable.
        self.assertNotIn('action="/basket/add/{}/"'.format(self.no_price.pk), card)
        self.assertRegex(card, r'<button[^>]*disabled')

    def test_detail_page_button_says_out_of_stock(self):
        response = self.client.get(self.out.get_absolute_url())
        html = response.content.decode()
        form = html[html.index('id="quick-view-add-to-basket-form"'):]
        form = form[:form.index('</form>')]
        self.assertRegex(form, r'disabled')
        self.assertIn('Out of stock', form)
        self.assertNotIn('Add to Cart', form)
