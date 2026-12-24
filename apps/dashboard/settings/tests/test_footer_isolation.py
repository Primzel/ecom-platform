"""Two stores, one cache: each store's eggs footer shows only its own settings and menu, cold or warm (SC-4).

Both stores' footer rows and footer menus are saved at the same frozen instant, so their versions (and so the
version part of every cache key) are identical. The schema name is then the only thing keeping the two stores'
cache entries apart, which is exactly what these tests pin down. All data is obviously fake (ACME-TEST, example.test).

Both stores are pinned to the installed, signed eggs theme and render through the real template engine, so the
footer comes from ThemeTemplateLoader exactly as on a storefront page. Each render also checks that the eggs footer
(not Oscar's default) was rendered, so a theme that stops resolving fails loudly instead of passing on an empty footer.
"""
import datetime
from unittest import mock

from django.contrib.auth.models import AnonymousUser
from django.core.cache import cache
from django.db import connection
from django.template import Context, engines
from django.test import RequestFactory
from django_tenants.utils import get_tenant_domain_model, get_tenant_model, schema_context, tenant_context

from apps.dashboard.configurable_menu.templatetags import menu_tags
from apps.dashboard.configurable_menu.tests.utils import make_item, make_menu, make_user
from apps.dashboard.settings import footer_services
from apps.dashboard.settings.context_processors import store
from apps.dashboard.settings.models import FooterSettings
from apps.dashboard.settings.tests.utils import TenantTestCase
from apps.subscriptions.resolver import invalidate_tenant
from apps.subscriptions.testing import put_on_unlimited_tier
from apps.themes import services as theme_services
from apps.themes.models import TenantThemePin
from apps.themes.resolver import active_theme, newest_approved
from apps.themes.testing import install_platform_themes, platform_superuser

EGGS_FOOTER_MARKER = '<footer class="bg-dark pt-5">'  # the eggs footer; Oscar's default is <footer class="container">
OTHER_SCHEMA = 'acme_test_footer_b'
FROZEN = datetime.datetime(2026, 1, 1, 12, 0, tzinfo=datetime.timezone.utc)
TAG_A, TAG_B = 'ACME-TEST-001', 'ACME-TEST-002'


def drop_other_tenant():
    with schema_context('public'):
        tenant = get_tenant_model().objects.filter(schema_name=OTHER_SCHEMA).first()
        if tenant:
            tenant.delete(force_drop=True)


def values(tag, network):
    """Everything a store's footer shows that is unique to that store; every value contains `tag`."""
    slug = tag.lower()
    return {
        'copyright': '{} copyright'.format(tag),
        'box_title': '{} Delivery'.format(tag),
        'box_text': '{} box text'.format(tag),
        'network': network,
        'social_url': 'https://example.test/{}'.format(slug),
        'column': '{} Help'.format(tag),
        'column_link': '{} Returns'.format(tag),
        'column_url': '/{}/returns/'.format(slug),
        'row_link': '{} Terms'.format(tag),
        'row_url': '/{}/terms/'.format(slug),
    }


STORE_A = values(TAG_A, 'facebook')
STORE_B = values(TAG_B, 'instagram')


def schema_less_footer_key(version=None):
    return 'store-footer:{}'.format(version or 'none')


def schema_less_menu_key(menu):
    return 'menus:footer:{}'.format(menu.version)


class FooterIsolationTests(TenantTestCase):
    @classmethod
    def setUpClass(cls):
        super().setUpClass()
        cls.addClassCleanup(drop_other_tenant)  # registered before creation: dropped even if setup fails midway
        with schema_context('public'):
            cls.other = get_tenant_model()(schema_name=OTHER_SCHEMA, name='ACME-TEST Footer B',
                                           paid_until=datetime.date(2099, 1, 1), on_trial=False)
            cls.other.save(verbosity=0)  # creates and migrates the schema
            get_tenant_domain_model().objects.create(domain='acme-test-footer-b.example.test', tenant=cls.other,
                                                     is_primary=True)
            put_on_unlimited_tier(cls.other)

    def setUp(self):
        super().setUp()
        for tenant in (self.tenant, self.other):
            invalidate_tenant(tenant)
            self.addCleanup(invalidate_tenant, tenant)
        cache.clear()
        self.addCleanup(cache.clear)
        self.engine = engines['django'].engine  # the real loader chain: ThemeTemplateLoader first
        self.pin_to_eggs()
        with mock.patch('django.utils.timezone.now', return_value=FROZEN):
            self.configure(self.tenant, 'acme-test-001-admin', STORE_A)
            self.configure(self.other, 'acme-test-002-admin', STORE_B)

    def pin_to_eggs(self):
        install_platform_themes()  # idempotent: restores the run's themes if another class cleaned the registry
        with schema_context('public'):
            eggs = newest_approved('eggs')
            self.assertIsNotNone(eggs, 'the eggs theme is not installed for this test run')
            for tenant in (self.tenant, self.other):
                theme_services.admin_pin(tenant, eggs, user=platform_superuser())
                self.addCleanup(TenantThemePin.objects.filter(tenant=tenant).delete)
        self.eggs = eggs

    def configure(self, tenant, username, store_values):
        with tenant_context(tenant):
            footer_services.save_footer({
                'version': None,
                'copyright_text': store_values['copyright'],
                'features': [{'icon': 'delivery', 'title': store_values['box_title'],
                              'text': store_values['box_text']}],
                'social_links': {store_values['network']: store_values['social_url']},
            }, make_user(username, staff=True))
            menu = make_menu(title='{} Footer menu'.format(store_values['copyright']))
            column = make_item(menu, name=store_values['column'], link_url='/{}/'.format(username))
            make_item(menu, name=store_values['column_link'], parent=column, link_url=store_values['column_url'])
            make_item(menu, name=store_values['row_link'], link_url=store_values['row_url'])
            menu.make_footer()

    def render(self, tenant):
        """The eggs footer as a storefront page renders it: the `store` context processor, then the partial."""
        with tenant_context(tenant):
            request = RequestFactory().get('/')
            request.tenant = tenant
            request.user = AnonymousUser()
            self.assertEqual(active_theme(), self.eggs)  # resolved per store from its own pin, never from a global
            context = Context(dict(store(request), request=request, user=request.user, homepage_url='/'))
            html = self.engine.get_template('oscar/partials/footer.html').render(context)
        self.assertIn(EGGS_FOOTER_MARKER, html, 'the eggs footer did not render for {}'.format(tenant.schema_name))
        return html

    def assert_shows_only(self, html, own, other_tag):
        for name in ('copyright', 'box_title', 'box_text', 'social_url', 'column', 'column_link', 'column_url',
                     'row_link', 'row_url'):
            with self.subTest(value=name):
                self.assertIn(own[name], html)
        self.assertIn('sb-{}'.format(own['network']), html)
        self.assertNotIn(other_tag, html)
        self.assertNotIn(other_tag.lower(), html)

    def test_versions_are_equal_so_only_the_schema_separates_the_keys(self):
        # Guards the premise of the other tests: if the versions differed, a schema-less key could still pass.
        keys = {}
        for tenant in (self.tenant, self.other):
            with tenant_context(tenant):
                menu = menu_tags.Menu.objects.get(is_footer=True)
                version = FooterSettings.current().updated_at.isoformat()
                keys[tenant.schema_name] = (version, menu.version, footer_services.cache_key(version),
                                            menu_tags.footer_menu_cache_key(menu))
        (version_a, menu_a, footer_key_a, menu_key_a), (version_b, menu_b, footer_key_b, menu_key_b) = keys.values()
        self.assertEqual(version_a, version_b)
        self.assertEqual(menu_a, menu_b)
        self.assertNotEqual(footer_key_a, footer_key_b)
        self.assertNotEqual(menu_key_a, menu_key_b)

    def test_each_store_renders_only_its_own_footer_cold_and_warm(self):
        cold_a = self.render(self.tenant)   # fills store A's cache entries
        cold_b = self.render(self.other)    # store B, with A's entries already warm
        warm_a = self.render(self.tenant)   # both stores now read from a warm cache
        warm_b = self.render(self.other)
        for label, html, own, other_tag in (('cold A', cold_a, STORE_A, TAG_B), ('cold B', cold_b, STORE_B, TAG_A),
                                            ('warm A', warm_a, STORE_A, TAG_B), ('warm B', warm_b, STORE_B, TAG_A)):
            with self.subTest(render=label):
                self.assert_shows_only(html, own, other_tag)
        self.assertEqual(cold_a, warm_a)
        self.assertEqual(cold_b, warm_b)

    def test_store_b_first_then_store_a_from_a_warm_cache(self):
        cold_b = self.render(self.other)
        warm_a = self.render(self.tenant)
        self.assert_shows_only(cold_b, STORE_B, TAG_A)
        self.assert_shows_only(warm_a, STORE_A, TAG_B)

    def test_the_warm_render_is_served_from_the_cache_under_the_stores_own_keys(self):
        self.render(self.tenant)
        self.render(self.other)
        for tenant, own in ((self.tenant, STORE_A), (self.other, STORE_B)):
            with tenant_context(tenant):
                cached_footer = cache.get(footer_services.cache_key(FooterSettings.current().updated_at.isoformat()))
                cached_menu = cache.get(menu_tags.footer_menu_cache_key(menu_tags.Menu.objects.get(is_footer=True)))
                self.assertEqual(connection.schema_name, tenant.schema_name)
            self.assertEqual(cached_footer['copyright_text'], own['copyright'])
            self.assertEqual([column['label'] for column in cached_menu['columns']], [own['column']])

    def test_a_schema_less_footer_key_would_leak_store_a_into_store_b(self):
        # Proves the isolation tests have teeth: drop the schema from the key and B serves A's cached footer.
        with mock.patch.object(footer_services, 'cache_key', schema_less_footer_key):
            self.render(self.tenant)
            leaked = self.render(self.other)
        self.assertIn(STORE_A['copyright'], leaked)
        self.assertNotIn(STORE_B['copyright'], leaked)

    def test_a_schema_less_menu_key_would_leak_store_a_into_store_b(self):
        with mock.patch.object(menu_tags, 'footer_menu_cache_key', schema_less_menu_key):
            self.render(self.tenant)
            leaked = self.render(self.other)
        self.assertIn(STORE_A['column'], leaked)
        self.assertNotIn(STORE_B['column'], leaked)
