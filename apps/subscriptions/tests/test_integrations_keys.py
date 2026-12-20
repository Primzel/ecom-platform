from django.test import SimpleTestCase

from apps.dashboard.configurable_menu.tests.utils import TenantTestCase
from apps.subscriptions import registry, resolver
from apps.subscriptions.paths import feature_for_path

KEYS = ('integrations.catalog', 'integrations.custom_scripts')


class IntegrationKeysTests(SimpleTestCase):
    def test_keys_are_features_off_by_default(self):
        for key in KEYS:
            with self.subTest(key=key):
                definition = registry.get(key)
                self.assertIsNotNone(definition)
                self.assertEqual(definition.kind, registry.FEATURE)
                self.assertFalse(definition.default)

    def test_dashboard_paths_are_gated(self):
        self.assertEqual(feature_for_path('/dashboard/integrations/'), 'integrations.catalog')
        self.assertEqual(feature_for_path('/dashboard/integrations/consent/'), 'integrations.catalog')
        self.assertEqual(feature_for_path('/dashboard/integrations/scripts/'), 'integrations.custom_scripts')
        self.assertEqual(feature_for_path('/dashboard/integrations/scripts/3/'), 'integrations.custom_scripts')
        # Activity is open to either entitlement; its view checks that (TierMiddleware can gate on one key only).
        self.assertIsNone(feature_for_path('/dashboard/integrations/activity/'))


class LegacyTierTests(TenantTestCase):
    def test_legacy_tier_has_both_keys_on(self):
        for key in KEYS:
            with self.subTest(key=key):
                self.assertTrue(resolver.has_feature(self.tenant, key))
