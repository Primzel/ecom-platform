import json
from unittest import mock

from django.core.cache import cache
from django.core.exceptions import ImproperlyConfigured
from django.http import HttpResponse, JsonResponse
from django.core import checks
from django.test import RequestFactory, SimpleTestCase, override_settings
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

    def test_script_hosts_only_in_general_zone(self):
        for zone in (zones.CHECKOUT, zones.PAYMENT):
            with self.subTest(zone=zone):
                d = directives(csp.build_policy('n', zone, GA4_TAGS))
                self.assertNotIn('https://cdn.example.test', ' '.join(d['script-src'] + d['connect-src']))
        d = directives(csp.build_policy('n', zones.CHECKOUT, GA4_TAGS))
        self.assertIn('https://www.googletagmanager.com', d['script-src'])

    def test_unknown_zone_is_treated_as_payment(self):
        d = directives(csp.build_policy('n', 'acme-test-unknown', GA4_TAGS))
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


class CspModeCheckTests(SimpleTestCase):
    def test_bad_mode_fails_the_system_check(self):
        from apps.dashboard.integrations.apps import check_csp_mode
        self.assertIn(check_csp_mode, checks.registry.registry.get_checks())
        for mode in ('report-only', 'enforce'):
            with self.subTest(mode=mode), override_settings(INTEGRATIONS_CSP_MODE=mode):
                self.assertEqual(check_csp_mode(None), [])
        with override_settings(INTEGRATIONS_CSP_MODE='off'):
            errors = check_csp_mode(None)
            self.assertEqual([error.id for error in errors], ['integrations.E001'])
            self.assertTrue(all(error.is_serious() for error in errors))
            self.assertIn('integrations.E001', [error.id for error in checks.run_checks()])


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

    def test_two_requests_get_different_nonces(self):
        first, _ = self.run_middleware(reverse('catalogue:index'), HttpResponse('<html></html>'))
        second, _ = self.run_middleware(reverse('catalogue:index'), HttpResponse('<html></html>'))
        self.assertNotEqual(first.csp_nonce, second.csp_nonce)

    def test_stricter_of_request_zone_and_path_zone_wins(self):
        def run(path, zone):
            request = RequestFactory().get(path)

            def view(req):
                req.resolver_match = resolve(path)
                req.integrations_zone = zone
                return HttpResponse('<html></html>')
            return IntegrationsCspMiddleware(view)(request)['Content-Security-Policy-Report-Only']
        # General claimed on a sensitive page: the path's payment zone wins (stripe sources present).
        sensitive = reverse('password-reset-confirm', args=['ACMETESTUID', 'ACME-TEST-TOKEN'])
        d = directives(run(sensitive, zones.GENERAL))
        self.assertIn('https://js.stripe.com', d['script-src'])
        self.assertNotIn('https://cdn.example.test', ' '.join(d['script-src']))
        # Payment claimed on a general page: still payment .
        d = directives(run(reverse('catalogue:index'), zones.PAYMENT))
        self.assertIn('https://js.stripe.com', d['script-src'])
        d = directives(run(reverse('catalogue:index'), zones.GENERAL))
        self.assertNotIn('https://js.stripe.com', d['script-src'])

    def test_claimed_dashboard_zone_cannot_remove_the_header(self):
        path = reverse('catalogue:index')
        request = RequestFactory().get(path)

        def view(req):
            req.resolver_match = resolve(path)
            req.integrations_zone = zones.DASHBOARD
            return HttpResponse('<html></html>')
        response = IntegrationsCspMiddleware(view)(request)
        policy = response['Content-Security-Policy-Report-Only']
        self.assertIn('https://js.stripe.com', policy)  # treated as payment

    def test_flatpage_flag_cannot_loosen_payment_or_dashboard(self):
        def run(path, resolved):
            request = RequestFactory().get(path)

            def view(req):
                req.resolver_match = resolve(path) if resolved else None
                req.integrations_flatpage = True
                req.integrations_zone = zones.GENERAL
                req.integrations_tags = GA4_TAGS
                return HttpResponse('<html></html>')
            return IntegrationsCspMiddleware(view)(request)
        sensitive = reverse('password-reset-confirm', args=['ACMETESTUID', 'ACME-TEST-TOKEN'])
        d = directives(run(sensitive, True)['Content-Security-Policy-Report-Only'])
        self.assertNotIn('https://cdn.example.test', d['script-src'])
        self.assertIn('https://js.stripe.com', d['script-src'])
        d = directives(run('/ipn/acme-test/', False)['Content-Security-Policy-Report-Only'])
        self.assertNotIn('https://www.googletagmanager.com', d['script-src'])
        self.assertNotIn('Content-Security-Policy-Report-Only', run(reverse('dashboard:index'), True))
        # An unresolved path flagged as a flatpage is a CMS page: general.
        d = directives(run('/acme-test-page/', False)['Content-Security-Policy-Report-Only'])
        self.assertIn('https://cdn.example.test', d['script-src'])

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
        self.assertIn('blocked=https://evil.example.test ', line)
        self.assertNotIn('x.js', line)
        self.assertIn('document=basket:summary', line)
        self.assertNotIn('ACME-TEST-SECRET', line)

    def test_rejects_bad_body_get_and_too_large(self):
        self.assertEqual(self.post('not json').status_code, 400)
        self.assertEqual(self.client.get(reverse('csp-report')).status_code, 405)
        self.assertEqual(self.post('x' * 9000).status_code, 413)

    def test_crafted_urls_do_not_crash(self):
        report = {'csp-report': {'blocked-uri': 'https://[::1/x', 'document-uri': 'http://[abc]/'}}
        with self.assertLogs('primzel.integrations', 'INFO') as logs:
            response = self.post(json.dumps(report))
        self.assertEqual(response.status_code, 204)
        self.assertIn('blocked=-', ' '.join(logs.output))
        self.assertIn('document=-', ' '.join(logs.output))

    def test_secrets_in_paths_are_not_logged(self):
        document = reverse('password-reset-confirm', args=['ACMETESTUID', 'ACMETESTTOKEN'])
        report = {'csp-report': {'effective-directive': 'script-src',
                                 'blocked-uri': 'https://cdn.example.test/p/ACMESECRET?x=1',
                                 'document-uri': 'https://shop.example.test' + document}}
        with self.assertLogs('primzel.integrations', 'INFO') as logs:
            self.assertEqual(self.post(json.dumps(report)).status_code, 204)
        line = ' '.join(logs.output)
        self.assertNotIn('ACMETESTTOKEN', line)
        self.assertNotIn('ACMETESTUID', line)
        self.assertNotIn('ACMESECRET', line)
        self.assertIn('blocked=https://cdn.example.test', line)
        self.assertIn('document=password-reset-confirm', line)

    def test_keyword_blocked_uri_and_unresolvable_document(self):
        report = {'csp-report': {'violated-directive': 'script-src', 'blocked-uri': 'inline',
                                 'document-uri': 'https://shop.example.test/acme-test-no-such-page/ACMESECRET/'}}
        with self.assertLogs('primzel.integrations', 'INFO') as logs:
            self.post(json.dumps(report))
        line = ' '.join(logs.output)
        self.assertIn('blocked=inline', line)
        self.assertIn('document=-', line)
        self.assertNotIn('ACMESECRET', line)

    def test_empty_report_is_not_logged(self):
        with self.assertNoLogs('primzel.integrations', 'INFO'):
            self.assertEqual(self.post('{"csp-report": {}}').status_code, 204)
            self.assertEqual(self.post('{}').status_code, 204)

    def test_negative_or_bad_content_length_is_refused(self):
        for value in ('-5', 'abc'):
            with self.subTest(value=value):
                response = self.post('{"csp-report": {"blocked-uri": "inline"}}', CONTENT_LENGTH=value)
                self.assertIn(response.status_code, (400, 413))

    def test_body_length_checked_after_reading(self):
        from apps.dashboard.integrations import report as report_module
        request = RequestFactory().post(reverse('csp-report'), data='{}', content_type='application/csp-report')
        request.META['CONTENT_LENGTH'] = '5'  # a lying header
        request._body = b'x' * (report_module.MAX_REPORT_BYTES + 1)
        self.assertEqual(report_module.csp_report(request).status_code, 413)

    @override_settings(INTEGRATIONS_CSP_REPORT_TENANT_LIMIT=3)
    def test_tenant_cap_enforced_across_clients(self):
        report = json.dumps({'csp-report': {'blocked-uri': 'inline'}})
        with self.assertLogs('primzel.integrations', 'INFO') as logs:
            statuses = [self.post(report, REMOTE_ADDR='192.0.2.%d' % i).status_code for i in range(1, 8)]
        self.assertEqual(set(statuses), {204})
        self.assertEqual(len(logs.output), 3)

    @override_settings(INTEGRATIONS_CSP_REPORT_TENANT_LIMIT=22)
    def test_over_limit_client_does_not_spend_tenant_budget(self):
        report = json.dumps({'csp-report': {'blocked-uri': 'inline'}})
        for _ in range(25):
            self.post(report, REMOTE_ADDR='192.0.2.1')
        with self.assertLogs('primzel.integrations', 'INFO') as logs:
            self.assertEqual(self.post(report, REMOTE_ADDR='192.0.2.2').status_code, 204)
        self.assertEqual(len(logs.output), 1)

    def test_buckets_are_per_schema_and_hashed(self):
        from apps.dashboard.integrations import report as report_module
        client_a = report_module.client_key('schema_a', '192.0.2.1')
        client_b = report_module.client_key('schema_b', '192.0.2.1')
        self.assertNotEqual(client_a, client_b)
        self.assertNotIn('192.0.2.1', client_a)
        self.assertNotEqual(report_module.tenant_key('schema_a'), report_module.tenant_key('schema_b'))

    def test_per_client_limit_returns_204_and_stops_logging(self):
        report = json.dumps({'csp-report': {'blocked-uri': 'inline'}})
        with self.assertLogs('primzel.integrations', 'INFO') as logs:
            statuses = [self.post(report).status_code for _ in range(25)]
        self.assertEqual(set(statuses), {204})
        self.assertEqual(len(logs.output), 20)
