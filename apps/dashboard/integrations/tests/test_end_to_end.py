"""Real requests through the whole middleware stack: the CSP header must allow every integration host the page
rendered (including flatpages served by the fallback middleware), and payment pages carry no integration hosts."""
import re

from django.contrib.sites.models import Site
from django.core.cache import cache
from django.test import override_settings
from django.urls import reverse
from django_tenants.test.client import TenantClient

from apps.dashboard.integrations import catalog, services
from apps.dashboard.integrations.tests.test_csp import directives
from apps.dashboard.integrations.tests.test_gtm import TEST_STORAGES, gtm_manager
from apps.dashboard.integrations.tests.test_provider_zones import IDS
from apps.dashboard.configurable_menu.tests.utils import make_page
from apps.dashboard.integrations.tests.utils import TenantTestCase, script_data, scripter

HEADER = 'Content-Security-Policy-Report-Only'
HOST = re.compile(r'(?:https|wss)://([a-z0-9.-]+)')
CUSTOM_HOST = 'cdn.example.test'


def integration_hosts():
    hosts = {CUSTOM_HOST}
    for provider in catalog.all_providers():
        for source in provider.script_sources + provider.connect_sources + provider.frame_sources:
            hosts.add(source.split('://', 1)[1].lstrip('*.'))
    return hosts


def allowed(origin, sources):
    host = origin.split('://', 1)[1]
    for source in sources:
        if source == origin:
            return True
        if source.startswith('https://*.') and host.endswith('.' + source[len('https://*.'):]):
            return True
    return False


class EndToEndCspTests(TenantTestCase):
    def setUp(self):
        super().setUp()
        cache.clear()
        storages = override_settings(STORAGES=TEST_STORAGES)  # no collectstatic manifest in tests
        storages.enable()
        self.addCleanup(storages.disable)
        user = gtm_manager()
        for provider in catalog.all_providers():
            services.save_integration(provider.key, {'enabled': True,
                                                     'config': {provider.fields[0].name: IDS[provider.key]}},
                                      None, user)
        services.create_script(script_data(kind='src', code='', src_url='https://{}/acme-test.js'.format(CUSTOM_HOST),
                                           allowed_hosts=[CUSTOM_HOST], consent_category='necessary'), scripter(),
                               True)
        self.client = TenantClient(self.tenant)

    def fetch(self, path):
        response = self.client.get(path)
        self.assertEqual(response.status_code, 200, path)
        nonce = response.wsgi_request.csp_nonce
        html = response.content.decode()
        # Integration output always carries the request nonce; theme scripts are outside this check.
        blocks = re.findall(r'<script\b[^>]*\bnonce="{}"[^>]*>.*?</script>'.format(re.escape(nonce)), html, re.S)
        rendered = {'https://' + host for block in blocks for host in HOST.findall(block)}
        return response, html, rendered, directives(response[HEADER])

    def assert_header_covers(self, rendered, policy):
        missing = [origin for origin in rendered if not allowed(origin, policy['script-src'])]
        self.assertEqual(missing, [])

    def test_general_page(self):
        _, html, rendered, policy = self.fetch(reverse('catalogue:index'))
        self.assertIn('https://' + CUSTOM_HOST, rendered)
        self.assertIn('https://www.googletagmanager.com', rendered)
        self.assertIn('https://static.hotjar.com', rendered)
        self.assert_header_covers(rendered, policy)

    def test_checkout_page(self):
        _, html, rendered, policy = self.fetch(reverse('customer:login'))
        self.assertEqual(rendered, {'https://www.googletagmanager.com'})  # GA4 only
        self.assertNotIn(CUSTOM_HOST, html)
        self.assert_header_covers(rendered, policy)
        self.assertNotIn('https://static.hotjar.com', policy['script-src'])

    def test_payment_page(self):
        _, html, rendered, policy = self.fetch(reverse('password-reset'))
        self.assertEqual(rendered, set())
        header = ' '.join(policy['script-src'] + policy['connect-src'] + policy['frame-src'])
        for host in integration_hosts():
            self.assertNotIn(host, header)
        self.assertNotIn('G-TEST0001', html)

    def test_flatpage(self):
        page = make_page('ACME-TEST Page', '/acme-test-page/')
        host = self.client.get('/').wsgi_request.get_host().split(':')[0]
        site, _ = Site.objects.get_or_create(domain=host, defaults={'name': 'ACME-TEST'})
        Site.objects.clear_cache()
        self.addCleanup(Site.objects.clear_cache)
        page.sites.add(site)
        response, html, rendered, policy = self.fetch('/acme-test-page/')
        self.assertIn('ACME-TEST Page', html)
        self.assertIn('https://' + CUSTOM_HOST, rendered)
        self.assert_header_covers(rendered, policy)
