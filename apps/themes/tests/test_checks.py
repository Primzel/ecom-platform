"""System checks that read the theme registry. All data is obviously fake (ACME-TEST)."""
from django.test import TestCase

from apps.themes.checks import check_reserved_store_names
from apps.themes.models import Theme


class ReservedStoreNameCheckTests(TestCase):
    def test_warns_for_non_store_theme_with_store_prefix(self):
        self.assertEqual(check_reserved_store_names(), [])
        Theme.objects.create(name='s9999-acme-test', display_name='ACME-TEST', tier=Theme.TIER_PLATFORM)
        warnings = check_reserved_store_names()
        self.assertEqual([w.id for w in warnings], ['themes.W003'])
        self.assertIn('s9999-acme-test', warnings[0].msg)

    def test_lookalikes_are_fine(self):
        Theme.objects.create(name='sx-acme-test', display_name='ACME-TEST', tier=Theme.TIER_PARTNER)
        Theme.objects.create(name='shop-acme-test', display_name='ACME-TEST', tier=Theme.TIER_PLATFORM)
        self.assertEqual(check_reserved_store_names(), [])

    def test_runs_only_with_database_checks(self):
        # It reads the registry, so it runs at migrate or `check --database default`, never in a plain `check`.
        from django.core import checks
        self.assertIn(checks.Tags.database, getattr(check_reserved_store_names, 'tags', ()))
        Theme.objects.create(name='s9998-acme-test', display_name='ACME-TEST', tier=Theme.TIER_PLATFORM)
        self.assertNotIn('themes.W003', [m.id for m in checks.run_checks()])
        self.assertIn('themes.W003', [m.id for m in checks.run_checks(databases=['default'])])
