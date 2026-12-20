import datetime

from django.core.cache import cache
from django.core.exceptions import ImproperlyConfigured
from django.test import override_settings
from django_tenants.utils import get_tenant_model

from apps.subscriptions import resolver, status
from apps.subscriptions.models import Entitlement, TenantEntitlementOverride, TenantSubscription, Tier
from apps.subscriptions.tests.utils import TODAY, SubscriptionTestCase, make_tier, set_value, subscribe

DAY = datetime.timedelta(days=1)


class StatusTests(SubscriptionTestCase):
    def test_statuses_from_dates(self):
        tier = make_tier()
        sub = subscribe(self.tenant, tier, period_end=TODAY, grace_until=TODAY + 3 * DAY)
        self.assertEqual(status.status_of(sub), status.ACTIVE)
        self.assertEqual(status.status_of(sub, TODAY + DAY), status.GRACE)
        self.assertEqual(status.status_of(sub, TODAY + 4 * DAY), status.EXPIRED)
        tier.is_trial = True
        self.assertEqual(status.status_of(sub), status.TRIAL)
        sub.suspended_at = datetime.datetime(2030, 6, 1)
        self.assertEqual(status.status_of(sub), status.SUSPENDED)
        self.assertEqual(status.status_of(None), status.NONE)


class ResolverTests(SubscriptionTestCase):
    def setUp(self):
        super().setUp()
        self.tier = make_tier()
        set_value(self.tier, 'dashboard.banners', enabled=True)
        set_value(self.tier, 'catalogue.max_products', limit=100)
        self.sub = subscribe(self.tenant, self.tier)

    def test_tier_values(self):
        self.assertTrue(resolver.has_feature(self.tenant, 'dashboard.banners'))
        self.assertEqual(resolver.get_limit(self.tenant, 'catalogue.max_products'), 100)
        self.assertEqual(resolver.get_entitlements(self.tenant).status, status.ACTIVE)

    def test_override_wins_until_it_expires(self):
        TenantEntitlementOverride.objects.create(
            tenant=self.tenant, entitlement=Entitlement.objects.get(key='catalogue.max_products'),
            limit=2000, expires_at=TODAY, note='ACME-TEST deal')
        self.assertEqual(resolver.get_limit(self.tenant, 'catalogue.max_products'), 2000)
        TenantEntitlementOverride.objects.update(expires_at=TODAY - DAY)  # queryset update sends no signal
        resolver.invalidate_tenant(self.tenant)
        self.assertEqual(resolver.get_limit(self.tenant, 'catalogue.max_products'), 100)

    def test_expired_uses_fallback_and_ignores_overrides(self):
        TenantEntitlementOverride.objects.create(
            tenant=self.tenant, entitlement=Entitlement.objects.get(key='dashboard.banners'), enabled=True,
            note='ACME-TEST deal')
        TenantSubscription.objects.filter(pk=self.sub.pk).update(current_period_end=TODAY - 10 * DAY,
                                                                 grace_until=TODAY - DAY)
        ents = resolver.get_entitlements(self.tenant)
        self.assertEqual(ents.status, status.EXPIRED)
        self.assertEqual(ents.tier_slug, Tier.fallback().slug)
        self.assertFalse(ents.has_feature('dashboard.banners'))
        self.assertEqual(ents.limit('catalogue.max_products'), 25)

    def test_no_subscription_uses_fallback(self):
        TenantSubscription.objects.filter(tenant=self.tenant).delete()
        ents = resolver.get_entitlements(self.tenant)
        self.assertEqual(ents.status, status.NONE)
        self.assertEqual(ents.limit('catalogue.max_products'), 25)

    def test_suspended_turns_everything_off(self):
        TenantSubscription.objects.filter(pk=self.sub.pk).update(suspended_at=datetime.datetime(2030, 6, 1))
        ents = resolver.get_entitlements(self.tenant)
        self.assertEqual(ents.status, status.SUSPENDED)
        self.assertFalse(ents.has_feature('payments.gateway.cod'))
        self.assertEqual(ents.limit('catalogue.max_products'), 0)

    def test_missing_value_uses_registry_default(self):
        self.tier.values.filter(entitlement__key='payments.gateway.cod').delete()
        self.assertTrue(resolver.has_feature(self.tenant, 'payments.gateway.cod'))

    def test_public_tenant_is_unrestricted(self):
        public = get_tenant_model()(schema_name='public')
        self.assertTrue(resolver.has_feature(public, 'dashboard.banners'))
        self.assertIsNone(resolver.get_limit(public, 'catalogue.max_products'))

    def test_unknown_key(self):
        with self.assertRaises(ImproperlyConfigured):
            resolver.has_feature(self.tenant, 'acme-test.unknown')
        with self.assertRaises(ImproperlyConfigured):
            resolver.get_limit(self.tenant, 'dashboard.banners')  # wrong kind
        with override_settings(SUBSCRIPTIONS_STRICT_KEYS=False):
            self.assertFalse(resolver.has_feature(self.tenant, 'acme-test.unknown'))
            self.assertEqual(resolver.get_limit(self.tenant, 'acme-test.unknown'), 0)

    def test_cache_is_cleared_on_changes(self):
        self.assertEqual(resolver.get_limit(self.tenant, 'catalogue.max_products'), 100)
        set_value(self.tier, 'catalogue.max_products', limit=5)  # tier change: all tenants
        self.assertEqual(resolver.get_limit(self.tenant, 'catalogue.max_products'), 5)
        TenantEntitlementOverride.objects.create(
            tenant=self.tenant, entitlement=Entitlement.objects.get(key='catalogue.max_products'), limit=7,
            note='ACME-TEST')  # tenant change
        self.assertEqual(resolver.get_limit(self.tenant, 'catalogue.max_products'), 7)
        self.sub.refresh_from_db()
        self.sub.tier = Tier.objects.get(slug='legacy')
        self.sub.save()  # tenant change: the subscription signal must clear this tenant's cache
        self.assertEqual(resolver.get_entitlements(self.tenant).tier_slug, 'legacy')
        TenantEntitlementOverride.objects.all().delete()
        self.assertIsNone(resolver.get_limit(self.tenant, 'catalogue.max_products'))

    def test_saving_an_entitlement_clears_the_cache(self):
        self.assertEqual(resolver.get_limit(self.tenant, 'catalogue.max_products'), 100)
        self.tier.values.filter(entitlement__key='catalogue.max_products').update(limit=9)  # no signal: stale
        self.assertEqual(resolver.get_limit(self.tenant, 'catalogue.max_products'), 100)
        entitlement = Entitlement.objects.get(key='catalogue.max_products')
        entitlement.label = 'ACME-TEST label'
        entitlement.save()
        self.assertEqual(resolver.get_limit(self.tenant, 'catalogue.max_products'), 9)

    def test_cache_eviction_does_not_revive_old_entries(self):
        self.assertEqual(resolver.get_limit(self.tenant, 'catalogue.max_products'), 100)
        set_value(self.tier, 'catalogue.max_products', limit=5)  # new every-store token, in the database
        cache.clear()  # eviction: the tokens live in the database, so nothing old can come back
        self.assertEqual(resolver.get_limit(self.tenant, 'catalogue.max_products'), 5)

    def test_missing_fallback_tier_is_logged(self):
        fallback = Tier.fallback()
        TenantSubscription.objects.filter(tier=fallback).delete()
        fallback.delete()  # its TierEntitlement rows go with it (CASCADE on tier)
        TenantSubscription.objects.filter(tenant=self.tenant).delete()
        with self.assertLogs('primzel.subscriptions', level='ERROR') as logs:
            ents = resolver.get_entitlements(self.tenant)
        self.assertEqual(ents.status, status.NONE)
        self.assertEqual(ents.tier_slug, '')
        self.assertEqual(len(logs.records), 1)
        self.assertIn('no fallback tier configured; schema={}'.format(self.tenant.schema_name), logs.output[0])
