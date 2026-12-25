"""Final review, Important 3: store-theme JS runs only on GENERAL pages; store-tier policies carry default-src,
img-src, connect-src, font-src, frame-src, form-action and frame-ancestors; dashboard and admin HTML is unframeable
and opened in its own browsing-context group (SC-7, SC-18, AC-4). All data is obviously fake (ACME-TEST)."""
from unittest import mock

from django.contrib.auth.models import AnonymousUser
from django.http import HttpResponse
from django.test import RequestFactory
from django.urls import resolve, reverse
from django.views.decorators.clickjacking import xframe_options_sameorigin

from apps.dashboard.integrations import csp, services, zones
from apps.dashboard.integrations.middleware import IntegrationsCspMiddleware
from apps.dashboard.integrations.tests.test_csp import directives
from apps.dashboard.integrations.tests.test_store_theme_csp import ENFORCE, NONCE, StoreCspTestCase
from apps.themes.resolver import ServedAsset

PATHS = {
    zones.GENERAL: lambda: reverse('catalogue:index'),
    zones.CHECKOUT: lambda: reverse('customer:login'),
    zones.PAYMENT: lambda: reverse('checkout:payment-details'),
}


class StoreZoneDirectiveTests(StoreCspTestCase):
    def policy(self, zone):
        path = PATHS[zone]()
        request = RequestFactory().get(path)
        request.user = AnonymousUser()
        live = self.live

        def view(req):
            req.resolver_match = resolve(path)
            req.integrations_tags = services.EMPTY_TAGS
            req.theme_served_version_id = live.pk
            req.theme_served_tier = live.theme.tier
            req.theme_served_asset = ServedAsset(live.theme.name, live.version, live.status, live.theme.owner_tenant_id)
            req.theme_preview_runs_js = False
            req.theme_preview_js_version_id = None
            req.theme_review_sandbox = False
            return HttpResponse('<html></html>')

        with mock.patch.object(csp, 'new_nonce', return_value=NONCE):
            response = IntegrationsCspMiddleware(view)(request)
        self.assertEqual(zones.zone_for(request), zone)
        return directives(response[ENFORCE])

    def theme_sources(self, sources):
        return [s for s in sources if '/theme-assets/' in s]

    def test_store_js_only_in_the_general_zone(self):
        self.assertEqual(len(self.theme_sources(self.policy(zones.GENERAL)['script-src'])), 1)
        for zone in (zones.CHECKOUT, zones.PAYMENT):
            with self.subTest(zone=zone):
                policy = self.policy(zone)
                self.assertEqual(self.theme_sources(policy['script-src']), [])
                self.assertNotIn("'self'", policy['script-src'])
                self.assertIn("'nonce-{}'".format(NONCE), policy['script-src'])

    def test_store_css_and_fonts_stay_off_payment_pages(self):
        self.assertTrue(self.theme_sources(self.policy(zones.CHECKOUT)['style-src']))
        payment = self.policy(zones.PAYMENT)
        self.assertEqual(self.theme_sources(payment['style-src']), [])
        self.assertEqual(self.theme_sources(payment['font-src']), [])

    def test_every_store_policy_names_the_fetch_and_navigation_directives(self):
        for zone in PATHS:
            with self.subTest(zone=zone):
                policy = self.policy(zone)
                for directive in ('default-src', 'script-src', 'style-src', 'img-src', 'connect-src', 'font-src',
                                  'frame-src', 'form-action', 'frame-ancestors', 'object-src', 'base-uri'):
                    self.assertIn(directive, policy)
                self.assertEqual(policy['default-src'], ["'self'"])
                self.assertEqual(policy['frame-ancestors'], ["'self'"])
                self.assertEqual(policy['object-src'], ["'none'"])
                self.assertNotIn('*', ' '.join(sum(policy.values(), [])))
                self.assertNotIn('https:', policy['img-src'])

    def test_img_src_names_the_stores_own_bucket_only(self):
        from django.db import connection
        storages = {'default': {'BACKEND': 'backends.storage_backends.MediaStorage'},
                    'staticfiles': {'BACKEND': 'django.contrib.staticfiles.storage.StaticFilesStorage'}}
        with self.settings(STORAGES=storages, AWS_S3_ENDPOINT_URL=None, AWS_S3_REGION_NAME='acme-test-1'), \
                mock.patch.object(connection.tenant, 's3_bucket_name', 'acme-test-bucket', create=True):
            sources = self.policy(zones.GENERAL)['img-src']
        self.assertIn('https://acme-test-bucket.s3.amazonaws.com', sources)
        self.assertFalse([s for s in sources if s.startswith('https://*.')])


class DashboardHeaderTests(StoreCspTestCase):
    def respond(self, view):
        path = reverse('dashboard:index')
        request = RequestFactory().get(path)
        request.user = AnonymousUser()
        response = IntegrationsCspMiddleware(view)(request)
        self.assertEqual(zones.zone_for(request), zones.DASHBOARD)
        return response

    def test_dashboard_html_is_unframeable_and_isolated(self):
        response = self.respond(lambda req: HttpResponse('<html></html>'))
        self.assertEqual(response['X-Frame-Options'], 'DENY')
        self.assertEqual(response['Content-Security-Policy'], "frame-ancestors 'none'")
        self.assertEqual(response['Cross-Origin-Opener-Policy'], 'same-origin')

    def test_a_same_origin_preview_view_keeps_its_own_framing(self):
        response = self.respond(xframe_options_sameorigin(lambda req: HttpResponse('<html></html>')))
        self.assertEqual(response['X-Frame-Options'], 'SAMEORIGIN')
        self.assertEqual(response['Content-Security-Policy'], "frame-ancestors 'self'")

    def test_a_views_own_policy_is_kept_and_gains_frame_ancestors(self):
        def view(req):
            response = HttpResponse('<html></html>')
            response['Content-Security-Policy'] = "default-src 'none'"
            return response
        self.assertEqual(self.respond(view)['Content-Security-Policy'], "default-src 'none'; frame-ancestors 'none'")

    def test_admin_paths_are_dashboard_paths(self):
        self.assertTrue(zones.is_dashboard_path('/admin/'))
        self.assertTrue(zones.is_dashboard_path(reverse('dashboard:index')))
        self.assertFalse(zones.is_dashboard_path(reverse('catalogue:index')))
