"""Session replay (Hotjar, Clarity) and automatic advanced matching (Meta, TikTok) read form input, so they run on
general pages only. GA4 also runs on checkout pages (including the purchase event). The CSP lists exactly the
providers that render in each zone."""
from django.core.cache import cache

from apps.dashboard.integrations import catalog, csp, services, zones
from apps.dashboard.integrations.tests.test_csp import directives
from apps.dashboard.integrations.tests.test_gtm import gtm_manager
from apps.dashboard.integrations.tests.utils import TenantTestCase

IDS = {'ga4': 'G-TEST0001', 'gtm': 'GTM-TEST01', 'meta_pixel': '1234567890123',
       'tiktok_pixel': 'ACMETEST0000000000AB', 'hotjar': '1234567', 'clarity': 'acmetest01'}
EXPECTED = {
    zones.GENERAL: {'ga4', 'gtm', 'meta_pixel', 'tiktok_pixel', 'hotjar', 'clarity'},
    zones.CHECKOUT: {'ga4'},
    zones.PAYMENT: set(),
    zones.DASHBOARD: set(),
}


class ProviderZoneTests(TenantTestCase):
    def setUp(self):
        super().setUp()
        cache.clear()
        user = gtm_manager()
        for provider in catalog.all_providers():
            field = provider.fields[0].name
            services.save_integration(provider.key, {'enabled': True, 'config': {field: IDS[provider.key]}}, None,
                                      user)

    def test_declared_zones(self):
        self.assertEqual(catalog.get('ga4').zones, frozenset({zones.GENERAL, zones.CHECKOUT}))
        for key in ('gtm', 'meta_pixel', 'tiktok_pixel', 'hotjar', 'clarity'):
            with self.subTest(key=key):
                self.assertEqual(catalog.get(key).zones, frozenset({zones.GENERAL}))

    def test_zone_matrix(self):
        for zone, expected in EXPECTED.items():
            with self.subTest(zone=zone):
                tags = services.active_tags(self.tenant, zone)
                self.assertEqual({provider.key for provider, _ in tags.integrations}, expected)

    def test_csp_sources_match_the_rendered_providers(self):
        every_source = set()
        for provider in catalog.all_providers():
            every_source |= set(provider.script_sources + provider.connect_sources + provider.frame_sources)
        for zone in (zones.GENERAL, zones.CHECKOUT, zones.PAYMENT):
            with self.subTest(zone=zone):
                tags = services.active_tags(self.tenant, zone)
                d = directives(csp.build_policy('n', zone, tags))
                rendered = [provider for provider, _ in tags.integrations]
                for name, attribute in (('script-src', 'script_sources'), ('connect-src', 'connect_sources'),
                                        ('frame-src', 'frame_sources')):
                    expected = {source for provider in rendered for source in getattr(provider, attribute)}
                    self.assertEqual(set(d[name]) & every_source, expected, name)

    def test_csp_drops_providers_not_allowed_in_the_zone_even_if_passed(self):
        tags = services.ActiveTags(((catalog.get('hotjar'), {'site_id': '1234567'}),), (),
                                   services.EMPTY_TAGS.consent)
        d = directives(csp.build_policy('n', zones.CHECKOUT, tags))
        self.assertNotIn('https://static.hotjar.com', d['script-src'])
        d = directives(csp.build_policy('n', zones.GENERAL, tags))
        self.assertIn('https://static.hotjar.com', d['script-src'])
