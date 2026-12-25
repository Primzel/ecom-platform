import datetime
import importlib
import types

from django.apps import apps as live_apps
from django.test import TestCase
from django_tenants.utils import get_public_schema_name

from apps.dashboard.configurable_menu.tests.utils import TenantTestCase

from apps.subscriptions import registry
from apps.subscriptions.models import Entitlement, SubscriptionEvent, TenantSubscription, Tier, TierEntitlement
from apps.subscriptions.services import validate_values
from apps.subscriptions.sync import sync_entitlements


class SeedTests(TestCase):
    def test_migration_seeded_every_key_and_both_tiers(self):
        keys = set(Entitlement.objects.filter(is_active=True).values_list('key', flat=True))
        self.assertEqual(keys, {d.key for d in registry.all_definitions()})
        legacy = Tier.objects.get(slug='legacy')
        free = Tier.objects.get(slug='free')
        self.assertTrue(free.is_fallback)
        self.assertFalse(legacy.is_public)
        # Custom themes are opt-in per tier (migration 0008), so existing stores stay off.
        for row in (TierEntitlement.objects.filter(tier=legacy).exclude(entitlement__key__startswith='themes.custom_')
                    .select_related('entitlement')):
            self.assertIn(row.value(), (True, None), row.entitlement.key)
        free_values = {r.entitlement.key: r.value() for r in free.values.select_related('entitlement')}
        self.assertEqual(free_values['catalogue.max_products'], 25)
        self.assertEqual(free_values['catalogue.max_categories'], 10)
        self.assertEqual(free_values['staff.max_users'], 2)
        self.assertEqual(free_values['domains.max_custom'], 0)
        self.assertIs(free_values['payments.gateway.cod'], True)
        self.assertIs(free_values['dashboard.banners'], False)

    def test_every_seeded_tier_row_passes_the_admin_validation(self):
        # The Legacy seed (0002) once stored enabled=True on limits too, which the admin refuses ("A limit is not
        # switched on or off"), so the Legacy tier could not be saved at all. Migration 0009 cleared it.
        for row in TierEntitlement.objects.select_related('entitlement', 'tier'):
            with self.subTest(tier=row.tier.slug, key=row.entitlement.key):
                validate_values(row.entitlement, enabled=row.enabled, limit=row.limit, unlimited=row.unlimited)

    def test_entitlement_labels_are_unique(self):
        labels = [d.label for d in registry.all_definitions()]
        self.assertEqual(sorted({label for label in labels if labels.count(label) > 1}), [])
        self.assertEqual(Entitlement.objects.get(key='themes.custom_themes_max').label, 'Custom themes allowed')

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


forwards = importlib.import_module('apps.subscriptions.migrations.0002_seed').forwards


def fake_editor(schema_name):
    return types.SimpleNamespace(connection=types.SimpleNamespace(schema_name=schema_name))


class SeedExistingTenantsTests(TenantTestCase):
    def setUp(self):
        TenantSubscription.objects.filter(tenant_id=self.tenant.pk).delete()
        SubscriptionEvent.objects.filter(tenant_id=self.tenant.pk).delete()

    def set_paid_until(self, value):
        type(self.tenant).objects.filter(pk=self.tenant.pk).update(paid_until=value)

    def run_seed(self, schema_name=None):
        forwards(live_apps, fake_editor(schema_name or get_public_schema_name()))

    def test_future_paid_until_is_kept_as_period_end(self):
        paid_until = datetime.date.today() + datetime.timedelta(days=90)
        self.set_paid_until(paid_until)
        self.run_seed()
        sub = TenantSubscription.objects.get(tenant_id=self.tenant.pk)
        self.assertEqual(sub.tier.slug, 'legacy')
        self.assertEqual(sub.current_period_end, paid_until)
        self.assertEqual(sub.grace_until, paid_until + datetime.timedelta(days=7))
        events = SubscriptionEvent.objects.filter(tenant_id=self.tenant.pk)
        self.assertEqual(events.count(), 1)
        self.assertEqual(events.get().action, 'migrated')

    def test_past_paid_until_gets_thirty_days(self):
        self.set_paid_until(datetime.date.today() - datetime.timedelta(days=10))
        self.run_seed()
        sub = TenantSubscription.objects.get(tenant_id=self.tenant.pk)
        expected = datetime.date.today() + datetime.timedelta(days=30)
        self.assertEqual(sub.tier.slug, 'legacy')
        self.assertEqual(sub.current_period_end, expected)
        self.assertEqual(sub.grace_until, expected + datetime.timedelta(days=7))

    def test_existing_subscription_is_left_unchanged(self):
        free = Tier.objects.get(slug='free')
        end = datetime.date.today() + datetime.timedelta(days=5)
        TenantSubscription.objects.create(tenant_id=self.tenant.pk, tier=free, current_period_end=end,
                                          grace_until=end + datetime.timedelta(days=1))
        self.set_paid_until(datetime.date.today() + datetime.timedelta(days=90))
        self.run_seed()
        sub = TenantSubscription.objects.get(tenant_id=self.tenant.pk)
        self.assertEqual(sub.tier.slug, 'free')
        self.assertEqual(sub.current_period_end, end)
        self.assertEqual(SubscriptionEvent.objects.filter(tenant_id=self.tenant.pk).count(), 0)

    def test_non_public_schema_does_nothing(self):
        self.run_seed(schema_name=self.tenant.schema_name)
        self.assertFalse(TenantSubscription.objects.filter(tenant_id=self.tenant.pk).exists())
        self.assertEqual(SubscriptionEvent.objects.filter(tenant_id=self.tenant.pk).count(), 0)
