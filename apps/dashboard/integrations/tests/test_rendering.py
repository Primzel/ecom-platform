import json
import re
from decimal import Decimal
from pathlib import Path
from types import SimpleNamespace
from unittest import mock

from django.conf import settings
from django.core.cache import cache
from django.template import Context, Engine, Template, engines
from django.test import RequestFactory, override_settings
from django.urls import resolve, reverse
from django.utils import translation
from django.utils.html import escape
from oscar.core.loading import get_model

from apps.dashboard.integrations import services
from apps.dashboard.integrations.constants import DEFAULT_BANNER_TEXT
from apps.dashboard.integrations.models import ConsentSettings
from apps.dashboard.integrations.tests.utils import TenantTestCase, manager, script_data, scripter, set_feature

Basket = get_model('basket', 'Basket')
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

    def test_each_theme_chain_renders_head_and_body_once(self):
        # Mirror the loader order: the theme directory first, then the shared templates, then the apps (Oscar).
        root = Path(settings.BASE_DIR) / 'templates'
        sources = Path(settings.BASE_DIR) / 'themes'  # theme sources (apps.themes packages)
        themes = {'default': ([root], 'oscar/base.html'),
                  'localhost_db': ([sources / 'localhost_db' / 'templates', root], 'oscar/base.html'),
                  'eggs': ([sources / 'eggs' / 'templates', root], 'oscar/egg-base.html')}
        for theme, (dirs, name) in themes.items():
            with self.subTest(theme=theme):
                default = engines['django'].engine
                engine = Engine(dirs=[str(d) for d in dirs], app_dirs=True, libraries=default.libraries,
                                builtins=default.builtins)
                request = RequestFactory().get(reverse('catalogue:index'))
                request.resolver_match = resolve(request.path)
                request.tenant = self.tenant
                request.csp_nonce = NONCE
                request.session = {}
                request.basket = Basket()
                html = engine.get_template(name).render(Context({'request': request}))
                self.assertEqual(html.count('id="integrations-config"'), 1)
                self.assertEqual(html.count('wait_for_update'), 1)
                self.assertEqual(html.count('integrations/integrations.js'), 1)
                # Tag managers load only through integrations (consent-gated), never hardcoded in a theme.
                # No GTM integration is set up here, so no GTM container or its noscript iframe may appear.
                self.assertNotIn('googletagmanager.com/ns.html', html)
                self.assertNotIn('GTM-', html)
                # No theme may post shopper emails to a third-party newsletter service.
                self.assertNotIn('list-manage.com', html)

    def product_page(self, product):
        path = reverse('catalogue:detail', kwargs={'product_slug': 'acme-test', 'pk': product.pk})
        request = RequestFactory().get(path)
        request.resolver_match = resolve(path)
        request.tenant = self.tenant
        request.csp_nonce = NONCE
        request.session = {}
        request.strategy = mock.Mock()
        request.strategy.fetch_for_product.return_value = SimpleNamespace(price=SimpleNamespace(
            exists=True, is_tax_known=True, incl_tax=Decimal('9.99'), excl_tax=Decimal('9.99'), currency='USD'))
        return request

    def test_product_title_cannot_break_out_of_the_events_script(self):
        from apps.dashboard.configurable_menu.tests.utils import make_product
        product = make_product('</script><script>ACME-TEST')
        request = self.product_page(product)
        html = PAGE.render(Context({'request': request, 'product': product}))
        self.assertIn('view_item', html)
        self.assertNotIn('</script><script>ACME-TEST', html)
        self.assertIn('\\u003C/script\\u003E', html)

    def test_event_failure_renders_the_page_without_the_event(self):
        from apps.dashboard.configurable_menu.tests.utils import make_product
        product = make_product('ACME-TEST Product')
        request = self.product_page(product)
        request.strategy.fetch_for_product.side_effect = RuntimeError('ACME-TEST')
        html = PAGE.render(Context({'request': request, 'product': product}))
        self.assertIn('googletagmanager.com/gtag/js', html)
        self.assertNotIn('view_item', html)

    def test_events_failure_in_the_tag_never_breaks_the_page(self):
        with mock.patch('apps.dashboard.integrations.events.page_events',
                        side_effect=RuntimeError('ACME-TEST secret')), \
                self.assertLogs('primzel.integrations', 'WARNING') as logs:
            _, html = self.render(reverse('catalogue:index'))
        self.assertIn('googletagmanager.com/gtag/js', html)
        found = re.search(r'id="integrations-events"[^>]*>(.*?)</script>', html).group(1)
        self.assertEqual(json.loads(found), [])
        self.assertIn('integrations_events_failed', logs.output[0])
        self.assertIn('error=RuntimeError', logs.output[0])
        self.assertNotIn('secret', ' '.join(logs.output))

    def test_default_banner_text_is_translated_at_render_time_not_cached(self):
        self.assertFalse(ConsentSettings.objects.exists())
        self.assertEqual(services.stored_config()['consent']['banner_text'], '')
        self.assertEqual(services.EMPTY_TAGS.consent['banner_text'], '')
        with translation.override('fr'):
            _, html = self.render(reverse('catalogue:index'))
            expected = str(DEFAULT_BANNER_TEXT)
        self.assertIn(escape(expected), html)
        self.assertEqual(services.stored_config()['consent']['banner_text'], '')
