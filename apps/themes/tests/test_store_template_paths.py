"""Final review, Critical 1: a store theme may only ship and serve storefront templates, and a store-tier theme never
renders on dashboard or admin pages (AC-6, SC-18). Regression tests from the review's probe (final_probe1.py).
All data is obviously fake (ACME-TEST)."""
import os
import tempfile
import types
from unittest import mock

from django.contrib.sessions.backends.signed_cookies import SessionStore
from django.core.exceptions import PermissionDenied
from django.template import engines
from django.test import SimpleTestCase
from django.urls import reverse
from django_tenants.test.client import TenantClient

from apps.dashboard.store_themes.constants import PERM_UPLOAD
from apps.themes import services
from apps.themes.models import TenantThemePin, Theme, ThemeVersion
from apps.themes.resolver import resolve
from apps.themes import store_validate
from apps.themes.store_validate import validate_store_package
from apps.themes.tests.test_store_resolver import PREVIEW, StoreResolverTestCase, make_request
from apps.themes.tests.test_store_services import store_user
from apps.themes.tests.test_views import use_plain_storages

PROBE_MANIFEST = {'name': 'acme-test-dash', 'version': '1.0.0', 'tier': 'store'}
PROBE_FILES = {
    'templates/oscar/dashboard/layout.html': b'<html><head><script src="/theme-assets/acme-test-dash/1.0.0/js/a.js">'
                                             b'</script></head><body>x</body></html>\n',
    'templates/admin/base_site.html': b'<p>x</p>\n',
    'static/js/a.js': b'var a = 1;\n',
}


class StoreTemplatePathLintTests(SimpleTestCase):
    def test_probe_dashboard_and_admin_files_are_refused(self):
        errors = validate_store_package(PROBE_MANIFEST, dict(PROBE_FILES))
        refused = {e.path for e in errors if e.rule == 'template-path'}
        self.assertEqual(refused, {'templates/oscar/dashboard/layout.html', 'templates/admin/base_site.html'})

    def test_non_storefront_names_are_refused(self):
        for name in ('dashboard/index.html', 'registration/login.html', '404.html', '500.html', '400.html',
                     '403.html', '403_csrf.html', 'oscar/404.html', 'oscar/communication/emails/base.html',
                     'themes/dashboard/theme_chooser.html', 'store_themes/my_themes.html',
                     'integrations/scripts.html', 'subscriptions/plan.html', 'django/forms/widgets/input.html',
                     'oscar/forms/widgets/date_picker.html', 'oscar/dashboard/layout.html', 'acme-test.html',
                     'oscar/registration/password_reset_email.html', 'oscar//catalogue/browse.html',
                     'oscar/catalogue/../dashboard/layout.html', './layout.html'):
            with self.subTest(name):
                self.assertFalse(store_validate.is_store_template_allowed(name))
                files = {f'templates/{name}': b'<p>ACME-TEST</p>\n'}
                self.assertIn('template-path', {e.rule for e in validate_store_package(PROBE_MANIFEST, files)})

    def test_storefront_and_theme_owned_names_are_allowed(self):
        for name in ('base.html', 'layout.html', 'oscar/layout.html', 'oscar/catalogue/browse.html',
                     'oscar/catalogue/partials/product.html', 'oscar/basket/basket.html',
                     'oscar/checkout/shipping_address.html', 'oscar/customer/login_registration.html',
                     'oscar/partials/footer.html', 'oscar/search/results.html', 'flatpages/default.html',
                     'partials/acme-test-card.html', 'layout/acme-test-base.html', 'theme/acme-test/a.html'):
            with self.subTest(name):
                self.assertTrue(store_validate.is_store_template_allowed(name))

    def test_payment_templates_keep_their_own_rule(self):
        files = {'templates/oscar/checkout/payment_method.html': b'<p>ACME-TEST</p>\n'}
        self.assertEqual({e.rule for e in validate_store_package(PROBE_MANIFEST, files)}, {'platform-template'})


class StoreTemplatePathLoaderTests(SimpleTestCase):
    def test_probe_loader_never_serves_a_store_dashboard_template(self):
        folder = tempfile.mkdtemp(prefix='acme-test-dash-')
        for name in ('oscar/dashboard/layout.html', 'admin/base_site.html', '404.html'):
            os.makedirs(os.path.dirname(os.path.join(folder, name)), exist_ok=True)
            with open(os.path.join(folder, name), 'w') as handle:
                handle.write('ACME-TEST STORE')
        fake = types.SimpleNamespace(pk=999999, version='1.0.0',
                                     theme=types.SimpleNamespace(tier=Theme.TIER_STORE, name='acme-test-dash'))
        engine = engines['django'].engine
        with mock.patch('apps.themes.loader._serving', lambda version: (fake, [folder])):
            for name in ('oscar/dashboard/layout.html', 'admin/base_site.html'):
                with self.subTest(name):
                    template = engine.get_template(name)
                    self.assertEqual(type(template).__name__, 'Template')
                    self.assertFalse(str(template.origin.name).startswith(folder))
            # Nothing else to fall back to: refused names are simply not found in the theme.
            from django.template import TemplateDoesNotExist
            with self.assertRaises(TemplateDoesNotExist):
                engine.get_template('404.html')


class StoreThemeNeverOnDashboardTests(StoreResolverTestCase):
    def dashboard_request(self, user, session):
        request = make_request(user, session)
        request.path_info = reverse('dashboard:index')
        return request

    def test_preview_is_not_applied_on_dashboard_paths(self):
        version = self.store_version()
        session = SessionStore()
        session[PREVIEW] = version.pk
        request = self.dashboard_request(self.uploader, session)
        self.assertIsNone(resolve(request))
        self.assertFalse(request.theme_preview_runs_js)
        self.assertIsNone(request.theme_preview_js_version_id)
        self.assertEqual(session[PREVIEW], version.pk)  # kept for the next storefront page
        storefront = make_request(self.uploader, session)
        storefront.path_info = reverse('catalogue:index')
        self.assertEqual(resolve(storefront).pk, version.pk)

    def test_store_pin_is_not_applied_on_dashboard_or_admin_paths(self):
        live = self.store_version(status=ThemeVersion.STATUS_APPROVED)
        TenantThemePin.objects.create(tenant=self.tenant, version=live)
        request = self.dashboard_request(self.publisher, SessionStore())
        self.assertIsNone(resolve(request))
        request.path_info = '/admin/'
        self.assertIsNone(resolve(request))

    def test_platform_pin_still_applies_on_dashboard_paths(self):
        TenantThemePin.objects.create(tenant=self.tenant, version=self.v1)
        self.assertEqual(resolve(self.dashboard_request(self.publisher, SessionStore())).pk, self.v1.pk)

    def test_dashboard_http_request_serves_platform_templates(self):
        use_plain_storages(self)
        version = self.store_version()
        client = TenantClient(self.tenant)
        client.force_login(self.uploader)
        session = client.session
        session[PREVIEW] = version.pk
        session.save()
        response = client.get(reverse('dashboard:index'))
        self.assertIsNone(response.wsgi_request.theme_served_version_id)
        self.assertIsNone(response.wsgi_request.theme_preview_js_version_id)


class StorePreviewAudienceTests(StoreResolverTestCase):
    def test_another_uploaders_version_is_not_previewable(self):
        version = self.store_version()  # uploaded by self.uploader
        peer = store_user('acme-test-peer-uploader', PERM_UPLOAD)
        session = SessionStore()
        session[PREVIEW] = version.pk
        with self.assertLogs('primzel.audit') as logs:
            self.assertIsNone(resolve(make_request(peer, session)))
        self.assertNotIn(PREVIEW, session)
        self.assertTrue(any('action=preview_denied' in line and 'reason=permission' in line for line in logs.output))
        with self.assertLogs('primzel.audit'), self.assertRaises(PermissionDenied):
            services.start_preview(types.SimpleNamespace(user=peer, session=SessionStore()), version)

    def test_publisher_may_preview_another_staff_members_version_without_js(self):
        version = self.store_version()
        session = SessionStore()
        with self.assertLogs('primzel.audit'):
            services.start_preview(types.SimpleNamespace(user=self.publisher, session=session), version)
        request = make_request(self.publisher, session)
        self.assertEqual(resolve(request).pk, version.pk)
        self.assertFalse(request.theme_preview_runs_js)
