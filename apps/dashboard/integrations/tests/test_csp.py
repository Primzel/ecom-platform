import json

from django.core.cache import cache
from django.core.exceptions import ImproperlyConfigured
from django.http import HttpResponse, JsonResponse
from django.test import RequestFactory, override_settings
from django.urls import resolve, reverse
from django_tenants.test.client import TenantClient

from apps.dashboard.integrations import catalog, csp, services, zones
from apps.dashboard.integrations.middleware import IntegrationsCspMiddleware
from apps.dashboard.integrations.tests.utils import TenantTestCase

GA4_TAGS = services.ActiveTags(((catalog.get('ga4'), {'measurement_id': 'G-TEST0001'}),),
                               ({'id': 1, 'placement': 'head', 'kind': 'src', 'code': '',
                                 'src_url': 'https://cdn.example.test/w.js', 'allowed_hosts': ['cdn.example.test'],
                                 'consent_category': 'necessary'},),
                               services.EMPTY_TAGS.consent)


def directives(policy):
    return {part.split()[0]: part.split()[1:] for part in policy.split('; ')}


class PolicyTests(TenantTestCase):
    def test_nonce_is_random_and_long(self):
        self.assertNotEqual(csp.new_nonce(), csp.new_nonce())
        self.assertGreaterEqual(len(csp.new_nonce()), 22)

    def test_general_zone_includes_provider_and_script_hosts(self):
        d = directives(csp.build_policy('acme-test-nonce', zones.GENERAL, GA4_TAGS))
        self.assertIn("'nonce-acme-test-nonce'", d['script-src'])
        self.assertIn('https://www.googletagmanager.com', d['script-src'])
        self.assertIn('https://cdn.example.test', d['script-src'])
        self.assertEqual(d['object-src'], ["'none'"])
        self.assertEqual(d['base-uri'], ["'self'"])
        self.assertEqual(d['report-uri'], [reverse('csp-report')])

    def test_payment_zone_has_no_third_party_tag_hosts(self):
        d = directives(csp.build_policy('n', zones.PAYMENT, GA4_TAGS))
        everything = ' '.join(d['script-src'] + d['connect-src'] + d['frame-src'])
        self.assertNotIn('googletagmanager', everything)
        self.assertNotIn('cdn.example.test', everything)

    @override_settings(INTEGRATIONS_CSP_MODE='enforce')
    def test_enforce_header(self):
        self.assertEqual(csp.header_name(), 'Content-Security-Policy')

    @override_settings(INTEGRATIONS_CSP_MODE='off')
    def test_unknown_mode_is_refused(self):
        with self.assertRaises(ImproperlyConfigured):
            csp.header_name()


class MiddlewareTests(TenantTestCase):
    def run_middleware(self, path, response):
        request = RequestFactory().get(path)

        def view(req):
            req.resolver_match = resolve(path)
            return response
        result = IntegrationsCspMiddleware(view)(request)
        return request, result

    def test_storefront_html_gets_report_only_header_with_the_request_nonce(self):
        request, response = self.run_middleware(reverse('catalogue:index'), HttpResponse('<html></html>'))
        policy = response['Content-Security-Policy-Report-Only']
        self.assertIn("'nonce-{}'".format(request.csp_nonce), policy)

    def test_dashboard_and_non_html_get_no_header(self):
        _, response = self.run_middleware(reverse('dashboard:index'), HttpResponse('<html></html>'))
        self.assertNotIn('Content-Security-Policy-Report-Only', response)
        _, response = self.run_middleware(reverse('catalogue:index'), JsonResponse({}))
        self.assertNotIn('Content-Security-Policy-Report-Only', response)


class ReportTests(TenantTestCase):
    def setUp(self):
        super().setUp()
        cache.clear()
        self.client = TenantClient(self.tenant)

    def post(self, body, **extra):
        return self.client.post(reverse('csp-report'), data=body, content_type='application/csp-report', **extra)

    def test_logs_directive_and_urls_without_query(self):
        report = {'csp-report': {'effective-directive': 'script-src',
                                 'blocked-uri': 'https://evil.example.test/x.js?token=ACME-TEST-SECRET',
                                 'document-uri': 'https://shop.example.test/basket/?session=ACME-TEST-SECRET'}}
        with self.assertLogs('primzel.integrations', 'INFO') as logs:
            response = self.post(json.dumps(report))
        self.assertEqual(response.status_code, 204)
        line = ' '.join(logs.output)
        self.assertIn('https://evil.example.test/x.js', line)
        self.assertNotIn('ACME-TEST-SECRET', line)

    def test_rejects_bad_body_get_and_too_large(self):
        self.assertEqual(self.post('not json').status_code, 400)
        self.assertEqual(self.client.get(reverse('csp-report')).status_code, 405)
        self.assertEqual(self.post('x' * 9000).status_code, 413)

    def test_rate_limited(self):
        statuses = [self.post('{}').status_code for _ in range(25)]
        self.assertIn(429, statuses)
