"""The footer seeder. Every value is obviously fake (ACME-TEST, example.test)."""
from oscar.core.loading import get_model

from apps.dashboard.configurable_menu.services import build_footer_tree
from apps.dashboard.settings import footer
from apps.dashboard.settings.models import FooterSettings
from apps.sandbox.seeders import resolve
from apps.sandbox.seeders.base import Context
from apps.sandbox.seeders.footer import FooterSeeder
from apps.sandbox.tests.test_seed_command import SandboxTestCase, seed

Menu = get_model('configurable_menu', 'PartnerConfigurableMenu')
FOOTER_MENU = 'ACME-TEST Footer menu'


class FooterSeedTests(SandboxTestCase):
    def test_dependencies(self):
        self.assertEqual([s.name for s in resolve(['footer'])], ['site', 'catalogue', 'menus', 'footer'])

    def test_seeds_the_footer_menu_and_settings(self):
        output = seed('--only', 'footer')
        menu = Menu.objects.get(title=FOOTER_MENU)
        self.assertTrue(menu.is_footer)
        tree = build_footer_tree(menu)
        self.assertEqual([c['label'] for c in tree['columns']], ['Shop', 'Help'])
        self.assertEqual([l['label'] for l in tree['links']], ['Privacy', 'Terms'])
        row = FooterSettings.current()
        self.assertEqual(footer.clean_features(row.features), row.features)
        self.assertEqual(footer.clean_social_links(row.social_links), row.social_links)
        self.assertTrue(row.copyright_text.startswith('ACME-TEST'))
        self.assertIn(FOOTER_MENU, output)

    def test_second_run_changes_nothing(self):
        seed('--only', 'footer')
        first = (Menu.objects.count(), FooterSettings.objects.count(), FooterSettings.current().features)
        seed('--only', 'footer')
        self.assertEqual((Menu.objects.count(), FooterSettings.objects.count(), FooterSettings.current().features),
                         first)

    def test_never_takes_over_the_store_own_footer(self):
        own = Menu.objects.create(title='Own footer (test)')
        own.make_footer()
        FooterSettings.objects.create(pk=1, copyright_text='Own copyright (test)')
        seed('--only', 'footer')
        own.refresh_from_db()
        self.assertTrue(own.is_footer)
        self.assertFalse(Menu.objects.get(title=FOOTER_MENU).is_footer)
        self.assertEqual(FooterSettings.current().copyright_text, 'Own copyright (test)')

    def test_reset_deletes_only_seeded_footer_settings(self):
        seed('--only', 'footer')
        seed('--only', 'footer', '--reset', '--yes')
        self.assertTrue(FooterSettings.current().copyright_text.startswith('ACME-TEST'))  # re-seeded after reset
        FooterSettings.objects.all().delete()
        FooterSettings.objects.create(pk=1, copyright_text='Own copyright (test)')
        FooterSeeder().reset(Context())
        self.assertEqual(FooterSettings.current().copyright_text, 'Own copyright (test)')

    def test_own_footer_menu_without_settings_row_is_left_alone(self):
        own = Menu.objects.create(title='Own footer (test)')
        own.make_footer()
        self.assertIsNone(FooterSettings.current())
        seed('--only', 'menus,footer')
        own.refresh_from_db()
        self.assertTrue(own.is_footer)
        self.assertFalse(Menu.objects.get(title=FOOTER_MENU).is_footer)
        self.assertIsNone(FooterSettings.current())
