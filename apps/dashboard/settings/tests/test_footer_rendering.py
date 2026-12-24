"""The eggs footer partial. All data is obviously fake (ACME-TEST, example.test)."""
from pathlib import Path
from types import SimpleNamespace

from django.conf import settings
from django.contrib.auth.models import AnonymousUser
from django.core.cache import cache
from django.template import Context, Engine, engines
from django.test import RequestFactory

from apps.dashboard.configurable_menu.tests.utils import make_item, make_menu
from apps.dashboard.settings import footer_services
from apps.dashboard.settings.tests.utils import TenantTestCase, make_setting, make_user

THEMES = Path(settings.BASE_DIR) / 'themes'
SHARED = Path(settings.BASE_DIR) / 'templates'
XSS = '<script>alert(1)</script>'


class EggsFooterTests(TenantTestCase):
    def setUp(self):
        super().setUp()
        cache.clear()
        default = engines['django'].engine
        # The loader order the eggs theme uses: its own templates, then the shared ones, then the apps.
        self.engine = Engine(dirs=[str(THEMES / 'eggs' / 'templates'), str(SHARED)], app_dirs=True,
                             libraries=default.libraries, builtins=default.builtins)

    def render(self, footer=None, user=None, setting=None, payment_methods=()):
        request = RequestFactory().get('/')
        request.tenant = self.tenant
        request.user = user or AnonymousUser()
        context = Context({'request': request, 'user': request.user, 'setting': setting, 'homepage_url': '/',
                           'payment_methods': payment_methods,
                           'footer': footer_services.storefront_footer() if footer is None else footer})
        return self.engine.get_template('oscar/partials/footer.html').render(context)

    def footer(self, **fields):
        return dict(footer_services.storefront_footer(), **fields)

    def test_unconfigured_footer_has_no_demo_content(self):
        html = self.render(setting=make_setting())
        for demo in ('10000', 'Money back', 'list-manage.com', 'cards-alt.png', 'social-btn', '/tos/',
                     '/privacy-policy/', 'googletagmanager', 'czi-rocket'):
            self.assertNotIn(demo, html)
        self.assertEqual(html.count('<footer'), 1)
        self.assertIn('ACME-TEST Store. All rights reserved.', html)

    def test_promise_boxes_social_links_contact_and_payment_methods(self):
        html = self.render(
            footer=self.footer(features=[{'icon': 'delivery', 'title': 'ACME-TEST Delivery', 'text': 'ACME-TEST'}],
                               social=[{'key': 'x', 'label': 'X', 'icon': 'twitter',
                                        'url': 'https://example.test/acme-test/x'}],
                               show_contact=True),
            setting=make_setting(store_phone_number='+00 0000', store_from_email='shop@example.test'),
            payment_methods=[SimpleNamespace(title='ACME-TEST Cash on delivery')])
        self.assertIn('czi-delivery', html)
        self.assertIn('ACME-TEST Delivery', html)
        self.assertIn('href="https://example.test/acme-test/x" target="_blank" rel="noopener noreferrer"', html)
        self.assertIn('href="tel:+00 0000"', html)
        self.assertIn('href="mailto:shop@example.test"', html)
        self.assertIn('ACME-TEST Cash on delivery', html)

    def test_hidden_blocks_stay_hidden(self):
        html = self.render(footer=self.footer(show_contact=False, show_payment_methods=False),
                           setting=make_setting(store_phone_number='+00 0000'),
                           payment_methods=[SimpleNamespace(title='ACME-TEST Cash on delivery')])
        self.assertNotIn('tel:', html)
        self.assertNotIn('ACME-TEST Cash on delivery', html)

    def test_store_text_is_escaped(self):
        html = self.render(footer=self.footer(features=[{'icon': 'card', 'title': XSS, 'text': XSS}],
                                              copyright_text=XSS))
        self.assertNotIn(XSS, html)
        self.assertIn('&lt;script&gt;alert(1)&lt;/script&gt;', html)

    def test_account_links_for_signed_in_customers_unless_hidden(self):
        customer = make_user('acme-test-customer')
        self.assertIn('Order tracking', self.render(user=customer))
        self.assertNotIn('Order tracking', self.render())
        self.assertNotIn('Order tracking', self.render(user=customer, footer=self.footer(show_account_links=False)))

    def test_footer_menu_columns_and_bottom_links(self):
        menu = make_menu(title='ACME-TEST Footer')
        menu.make_footer()
        shop = make_item(menu, name='ACME-TEST Shop')
        make_item(menu, name='ACME-TEST Eggs', parent=shop, link_url='/acme-test/eggs/')
        make_item(menu, name='ACME-TEST Privacy', link_url='/acme-test/privacy/')
        html = self.render()
        self.assertIn('ACME-TEST Shop', html)
        self.assertIn('href="/acme-test/eggs/"', html)
        self.assertIn('href="/acme-test/privacy/"', html)

    def test_copyright_text_replaces_the_default_and_powered_by_stays(self):
        html = self.render(footer=self.footer(copyright_text='ACME-TEST © Sandbox'), setting=make_setting())
        self.assertIn('ACME-TEST © Sandbox', html)
        self.assertNotIn('All rights reserved', html)
        self.assertIn('Powered by', html)

    def test_renders_without_store_context(self):
        # The public schema's context processor adds no `setting` or `footer`.
        html = self.render(footer={})
        self.assertEqual(html.count('<footer'), 1)
        self.assertIn('All rights reserved', html)

    def test_eggs_pages_include_the_footer_once(self):
        base = self.engine.get_template('oscar/egg-base.html').source
        self.assertEqual(base.count('{% include "oscar/partials/footer.html" %}'), 1)
        self.assertNotIn('<footer', base)
        self.assertNotIn('partials/footer.html', self.engine.get_template('oscar/layout.html').source)
