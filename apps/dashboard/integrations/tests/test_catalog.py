import re

from django.template.loader import get_template
from django.test import SimpleTestCase

from apps.dashboard.integrations import catalog

SOURCE = re.compile(r'(https|wss)://(\*\.)?[a-z0-9.-]+\.[a-z]{2,}')
GOOD = {'ga4': 'G-TEST0001', 'gtm': 'GTM-TEST01', 'meta_pixel': '1234567890123', 'tiktok_pixel': 'ACMETEST0000000000AB',
        'hotjar': '1234567', 'clarity': 'acmetest01'}
BAD = ['', ' G-TEST0001', 'G-TEST0001\n', "G-1');alert(1);//", '<script>', 'GTM-TEST01"', '../x']


class CatalogTests(SimpleTestCase):
    def test_v1_providers(self):
        self.assertEqual([p.key for p in catalog.all_providers()], list(GOOD))

    def test_each_provider_accepts_a_good_id_and_rejects_bad_ones(self):
        for provider in catalog.all_providers():
            field = provider.fields[0]
            with self.subTest(provider=provider.key):
                self.assertTrue(field.pattern.fullmatch(GOOD[provider.key]))
                for value in BAD:
                    self.assertIsNone(field.pattern.fullmatch(value), value)

    def test_sources_are_plain_csp_host_sources(self):
        for provider in catalog.all_providers():
            for source in provider.script_sources + provider.connect_sources + provider.frame_sources:
                with self.subTest(provider=provider.key, source=source):
                    self.assertTrue(SOURCE.fullmatch(source))

    def test_templates_exist(self):
        for provider in catalog.all_providers():
            get_template(provider.template)

    def test_unknown_key(self):
        self.assertIsNone(catalog.get('acme-test-unknown'))
