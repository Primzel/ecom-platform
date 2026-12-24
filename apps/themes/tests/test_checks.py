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
