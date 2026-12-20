"""The purchase event on the real Oscar thank-you page, through the full middleware stack."""
import json
import logging
import re
from unittest import mock

from django.contrib.auth import get_user_model
from django.core.cache import cache
from django.contrib.sites.models import Site
from django.test import RequestFactory, override_settings
from django.urls import reverse
from django_tenants.test.client import TenantClient
from oscar.test.factories import create_order

from apps.checkout.applicator import SurchargeApplicator
from apps.dashboard.integrations import events, services
from apps.dashboard.integrations.tests.test_gtm import TEST_STORAGES
from apps.dashboard.integrations.tests.utils import TenantTestCase, make_user, manager

ORDER_NUMBER = 'ACMETEST100042'


class ThankYouPurchaseTests(TenantTestCase):
    def setUp(self):
        super().setUp()
        cache.clear()
        storages = override_settings(STORAGES=TEST_STORAGES)  # no collectstatic manifest in tests
        storages.enable()
        self.addCleanup(storages.disable)
        services.save_integration('ga4', {'enabled': True, 'config': {'measurement_id': 'G-TEST0001'}}, None,
                                  manager())
        # This project's surcharge applicator reads the payment method from a request, which the factory lacks.
        # The order's factory product has no image; keep the thumbnail library's missing-file errors out of the output.
        thumbnails = logging.getLogger('sorl.thumbnail')
        self.addCleanup(thumbnails.setLevel, thumbnails.level)
        thumbnails.setLevel(logging.CRITICAL)
        self.shopper = make_user('acme-test-shopper')
        # Orders record their site, found from the request's host.
        host = self.tenant.get_primary_domain().domain
        Site.objects.get_or_create(domain=host, defaults={'name': 'ACME-TEST'})
        Site.objects.clear_cache()
        self.addCleanup(Site.objects.clear_cache)
        with mock.patch.object(SurchargeApplicator, 'get_payment_method', return_value=None):
            self.order = create_order(number=ORDER_NUMBER, user=self.shopper, request=RequestFactory().get('/', HTTP_HOST=host))
        self.client = TenantClient(self.tenant)

    def page_events(self, response):
        html = response.content.decode()
        found = re.search(r'<script id="integrations-events" type="application/json">(.*?)</script>', html, re.S)
        self.assertIsNotNone(found)
        return json.loads(found.group(1)), html

    def integration_output(self, response, html):
        """Every block the integrations rendered: nonced scripts and the JSON blocks."""
        nonce = re.escape(response.wsgi_request.csp_nonce)
        blocks = re.findall(r'<script\b[^>]*\bnonce="{}"[^>]*>.*?</script>'.format(nonce), html, re.S)
        blocks += re.findall(r'<script id="integrations-[a-z]+" type="application/json">.*?</script>', html, re.S)
        return '\n'.join(blocks)

    def test_the_session_that_placed_the_order_gets_one_purchase_event(self):
        self.client.force_login(self.shopper)
        session = self.client.session
        session['checkout_order_id'] = self.order.pk  # as Oscar's handle_successful_order does
        session.save()
        response = self.client.get(reverse('checkout:thank-you'))
        self.assertEqual(response.status_code, 200)
        found, html = self.page_events(response)
        purchases = [event for event in found if event['event'] == 'purchase']
        self.assertEqual(len(purchases), 1)
        self.assertEqual(purchases[0]['ecommerce']['transaction_id'], events._transaction_id(self.order))
        self.assertNotIn(ORDER_NUMBER, self.integration_output(response, html))
        # A reload sends nothing again.
        found, _ = self.page_events(self.client.get(reverse('checkout:thank-you')))
        self.assertEqual([event for event in found if event['event'] == 'purchase'], [])

    def test_superuser_loading_any_order_gets_no_event(self):
        admin = get_user_model().objects.create_superuser('acme-test-admin', 'acme-test-admin@example.test', None)
        self.client.force_login(admin)
        response = self.client.get(reverse('checkout:thank-you'), {'order_number': ORDER_NUMBER})
        self.assertEqual(response.status_code, 200)
        self.assertEqual(response.context['order'].pk, self.order.pk)
        found, html = self.page_events(response)
        self.assertEqual(found, [])
        self.assertNotIn(ORDER_NUMBER, self.integration_output(response, html))
