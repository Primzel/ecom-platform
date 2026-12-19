import json
import re

from django.core.cache import cache
from django.template import Context, Template
from django.test import override_settings
from django.test import RequestFactory
from django.urls import resolve, reverse

from apps.dashboard.integrations import services
from apps.dashboard.integrations.tests.utils import TenantTestCase, manager, script_data, scripter, set_feature

PAGE = Template('{% load integrations_tags %}<head>{% integrations_head %}</head><body>{% integrations_body %}</body>')
NONCE = 'acme-test-nonce'


class RenderingTests(TenantTestCase):
    def setUp(self):
        super().setUp()
        # The deployed static storage needs a collectstatic manifest, which tests don't have.
        storages = override_settings(STORAGES={
            'default': {'BACKEND': 'django.core.files.storage.FileSystemStorage'},
            'staticfiles': {'BACKEND': 'django.contrib.staticfiles.storage.StaticFilesStorage'},
        })
        storages.enable()
        self.addCleanup(storages.disable)
        cache.clear()
        self.manager = manager()
        services.save_integration('ga4', {'enabled': True, 'config': {'measurement_id': 'G-TEST0001'}}, None,
                                  self.manager)
        services.create_script(script_data(code="window.acmeTest = 'ACME-TEST-INLINE';"), scripter(), True)

    def render(self, path, **context):
        request = RequestFactory().get(path)
        request.resolver_match = resolve(path)
        request.tenant = self.tenant
        request.csp_nonce = NONCE
        request.session = {}
        html = PAGE.render(Context(dict(context, request=request)))
        return request, html

    def assert_nothing_rendered(self, html):
        # Included templates end with a newline, so compare content, not exact text.
        self.assertNotIn('<script', html)
        self.assertNotIn('integrations-consent', html)

    def test_general_page_renders_catalog_and_custom_with_nonce_and_consent_gating(self):
        request, html = self.render(reverse('catalogue:index'))
        self.assertIn('googletagmanager.com/gtag/js?id=G-TEST0001', html)
        self.assertIn('ACME-TEST-INLINE', html)
        executable = [tag for tag in re.findall(r'<script\b[^>]*>', html) if 'application/json' not in tag]
        self.assertTrue(executable)
        for tag in executable:
            self.assertIn('nonce="{}"'.format(NONCE), tag)
        self.assertIn('data-consent="analytics"', html)  # GA4 and the custom script wait for consent
        self.assertIn('id="integrations-consent"', html)
        config = json.loads(re.search(r'id="integrations-config"[^>]*>(.*?)</script>', html).group(1))
        self.assertEqual(config, {'gated': True, 'consentVersion': 1, 'providers': {'ga4': 'analytics'}})
        self.assertEqual(request.integrations_zone, 'general')

    def test_checkout_page_has_no_custom_scripts(self):
        _, html = self.render(reverse('checkout:shipping-address'))
        self.assertIn('G-TEST0001', html)
        self.assertNotIn('ACME-TEST-INLINE', html)

    def test_payment_and_dashboard_pages_render_nothing(self):
        for path in (reverse('checkout:payment-details'), reverse('dashboard:index')):
            with self.subTest(path=path):
                _, html = self.render(path)
                self.assert_nothing_rendered(html)

    def test_banner_off_loads_tags_without_gating(self):
        services.save_consent({'banner_enabled': False, 'banner_text': 'ACME-TEST', 'privacy_url': '',
                               'reprompt': False}, None, self.manager)
        _, html = self.render(reverse('catalogue:index'))
        self.assertNotIn('type="text/plain"', html)
        self.assertNotIn('id="integrations-consent"', html)

    def test_entitlement_off_renders_nothing(self):
        set_feature(self.tenant, 'integrations.catalog', False)
        set_feature(self.tenant, 'integrations.custom_scripts', False)
        _, html = self.render(reverse('catalogue:index'))
        self.assert_nothing_rendered(html)

    def test_banner_text_is_escaped(self):
        services.save_consent({'banner_enabled': True, 'banner_text': '<img src=x onerror=alert(1)>',
                               'privacy_url': '', 'reprompt': False}, None, self.manager)
        _, html = self.render(reverse('catalogue:index'))
        self.assertNotIn('<img src=x', html)
        self.assertIn('&lt;img src=x', html)

    def test_sensitive_pages_render_nothing(self):
        for name in ('password-reset', 'customer:register'):
            with self.subTest(name=name):
                _, html = self.render(reverse(name))
                self.assert_nothing_rendered(html)

    def test_theme_templates_compile(self):
        from django.template.loader import get_template
        for name in ('oscar/base.html', 'eggs/templates/oscar/egg-base.html'):
            with self.subTest(name=name):
                get_template(name)
