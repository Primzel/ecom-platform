"""#69: each payment method on the eggs payment step has its own form, ids and title, so the chosen one is posted."""
import re
from collections import Counter
from types import SimpleNamespace

from django.template.loader import render_to_string
from django.test import RequestFactory, override_settings

from apps.catalogue.tests.utils import TenantTestCase

ID_RE = re.compile(r'\sid="([^"]+)"')
FORM_RE = re.compile(r'<form[^>]*id="([^"]+)"[^>]*>.*?name="payment_method"[^>]*value="(\d+)"', re.S)


def method(pk, slug, title, charges=0):
    return SimpleNamespace(id=pk, pk=pk, title=title, charges=charges, price_currency='GBP',
                           publishable_key='pk_test_ACME-TEST', payment_gateway=SimpleNamespace(slug=slug))


class EggsPaymentPartialTests(TenantTestCase):
    def setUp(self):
        super().setUp()
        # {% static %} in the Stripe partial; the S3 manifest storage has no manifest in tests.
        self.enterContext(override_settings(STORAGES={
            'default': {'BACKEND': 'django.core.files.storage.FileSystemStorage'},
            'staticfiles': {'BACKEND': 'django.contrib.staticfiles.storage.StaticFilesStorage'},
        }))

    def render(self, *methods):
        request = RequestFactory().get('/checkout/payment-details/')
        return ''.join(render_to_string('oscar/checkout/partials/{}.html'.format(m.payment_gateway.slug),
                                        {'payment_method': m}, request=request) for m in methods)

    def assert_each_control_posts_its_own_method(self, html, methods):
        forms = dict(FORM_RE.findall(html))  # form id -> payment_method value
        self.assertEqual(sorted(int(v) for v in forms.values()), sorted(m.id for m in methods))
        for target in re.findall(r'form="([^"]+)"', html) + re.findall(r"\$\('#([^']+)'\)\.submit", html):
            self.assertIn(target, forms, 'control points at a form that does not exist: {}'.format(target))
        return forms

    def test_two_cod_methods_have_unique_ids_and_post_their_own_method(self):
        methods = [method(15, 'cod', 'ACME-TEST COD'), method(16, 'cod', 'ACME-TEST COD + fee', charges=2.5)]
        html = self.render(*methods)
        self.assertEqual([i for i, n in Counter(ID_RE.findall(html)).items() if n > 1], [])
        forms = self.assert_each_control_posts_its_own_method(html, methods)
        # The fee method's Select button submits the fee method's form.
        fee = html[html.index('ACME-TEST COD + fee'):]
        target = re.search(r'form="([^"]+)"', fee).group(1)
        self.assertEqual(forms[target], '16')
        for href in re.findall(r'href="#([^"]+)"', html):
            self.assertIn('id="{}"'.format(href), html)

    def test_cod_heading_shows_the_method_title(self):
        html = self.render(method(15, 'cod', 'ACME-TEST COD'), method(16, 'cod', 'ACME-TEST COD + fee', charges=2.5))
        self.assertIn('ACME-TEST COD +', html)
        self.assertNotIn('Cash on Delivery', html)
        self.assertNotIn('Cash\n', html)

    def test_titles_are_escaped(self):
        html = self.render(method(15, 'cod', 'ACME-TEST <b>bold</b>'))
        self.assertIn('ACME-TEST &lt;b&gt;bold&lt;/b&gt;', html)

    def test_two_easypaisa_methods_have_unique_ids(self):
        methods = [method(21, 'easypaisa', 'ACME-TEST Easypaisa'), method(22, 'easypaisa', 'ACME-TEST Easypaisa 2')]
        html = self.render(*methods)
        self.assertEqual([i for i, n in Counter(ID_RE.findall(html)).items() if n > 1], [])
        self.assert_each_control_posts_its_own_method(html, methods)
        self.assertIn('ACME-TEST Easypaisa 2', html)

    def test_two_stripe_methods_have_unique_ids_and_mount_separately(self):
        methods = [method(31, 'stripe', 'ACME-TEST Stripe'), method(32, 'stripe', 'ACME-TEST Stripe EUR')]
        html = self.render(*methods)
        self.assertEqual([i for i, n in Counter(ID_RE.findall(html)).items() if n > 1], [])
        self.assert_each_control_posts_its_own_method(html, methods)
        self.assertIn('ACME-TEST Stripe EUR', html)
        # Each method's script mounts its own card element; none overwrites window.onload.
        self.assertNotRegex(html, r'(?m)^\s*onload\s*=')
        for m in methods:
            self.assertIn("'#card-element-{}'".format(m.id), html)

    def test_stripe_publishable_key_is_js_escaped(self):
        m = method(31, 'stripe', 'ACME-TEST Stripe')
        m.publishable_key = "pk_test_ACME');alert(1);//"
        html = self.render(m)
        self.assertNotIn("pk_test_ACME');alert(1)", html)


class EggsPreviewErrorTests(EggsPaymentPartialTests):
    def test_payment_error_is_shown_on_the_review_page(self):
        """#72: a refused payment re-renders the review page; the shopper must see why."""
        from unittest import mock
        request = RequestFactory().get('/checkout/preview/')
        request.basket = mock.MagicMock(is_empty=True, num_items=0)
        html = render_to_string('oscar/checkout/preview.html', {'error': 'ACME-TEST <b>refused</b>', 'basket': request.basket},
                                request=request)
        self.assertIn('data-checkout-error>ACME-TEST &lt;b&gt;refused&lt;/b&gt;</div>', html)

    def test_payment_error_is_shown_on_the_payment_step(self):
        """#72: UnableToTakePayment re-renders the payment step with the error."""
        from unittest import mock
        request = RequestFactory().get('/checkout/payment-details/')
        request.basket = mock.MagicMock(is_empty=True, num_items=0)
        html = render_to_string('oscar/checkout/payment_details.html',
                                {'error': 'ACME-TEST <b>refused</b>', 'basket': request.basket, 'payment_methods': []},
                                request=request)
        self.assertIn('data-checkout-error>ACME-TEST &lt;b&gt;refused&lt;/b&gt;</div>', html)
