from django.test import TestCase

from apps.subscriptions import registry
from apps.subscriptions.models import Entitlement, Tier, TierEntitlement
from apps.subscriptions.sync import sync_entitlements


class SeedTests(TestCase):
    def test_migration_seeded_every_key_and_both_tiers(self):
        keys = set(Entitlement.objects.filter(is_active=True).values_list('key', flat=True))
        self.assertEqual(keys, {d.key for d in registry.all_definitions()})
        legacy = Tier.objects.get(slug='legacy')
        free = Tier.objects.get(slug='free')
        self.assertTrue(free.is_fallback)
        self.assertFalse(legacy.is_public)
        for row in TierEntitlement.objects.filter(tier=legacy).select_related('entitlement'):
            self.assertIn(row.value(), (True, None), row.entitlement.key)
        free_values = {r.entitlement.key: r.value() for r in free.values.select_related('entitlement')}
        self.assertEqual(free_values['catalogue.max_products'], 25)
        self.assertEqual(free_values['catalogue.max_categories'], 10)
        self.assertEqual(free_values['staff.max_users'], 2)
        self.assertEqual(free_values['domains.max_custom'], 0)
        self.assertIs(free_values['payments.gateway.cod'], True)
        self.assertIs(free_values['dashboard.banners'], False)

    def test_sync_deactivates_unknown_keys_and_fills_missing_rows(self):
        stale = Entitlement.objects.create(key='acme-test.removed', kind=registry.FEATURE, label='x', group='x')
        tier = Tier.objects.create(name='ACME-TEST New', slug='acme-test-new')
        TierEntitlement.objects.filter(tier=tier).delete()
        result = sync_entitlements()
        stale.refresh_from_db()
        self.assertFalse(stale.is_active)
        self.assertEqual(result['deactivated'], 1)
        self.assertEqual(tier.values.count(), len(registry.all_definitions()))
        products = tier.values.get(entitlement__key='catalogue.max_products')
        self.assertEqual(products.value(), 0)

    def test_sync_keeps_admin_edited_labels(self):
        Entitlement.objects.filter(key='dashboard.banners').update(label='ACME-TEST Label')
        sync_entitlements()
        self.assertEqual(Entitlement.objects.get(key='dashboard.banners').label, 'ACME-TEST Label')
