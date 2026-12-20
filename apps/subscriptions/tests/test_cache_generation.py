"""Entitlement cache invalidation across workers and transactions.

Each gunicorn worker has its own LocMemCache, so a change handled by one worker must make every other worker's
cached entitlements stale, and a change that rolls back must leave every cache correct. Two LocMemCache instances
stand in for two workers. TestCase never runs on-commit callbacks, so these tests also show that correctness does
not depend on them.
"""
from unittest import mock

from django.core.cache.backends.locmem import LocMemCache
from django.db import transaction

from apps.subscriptions import resolver
from apps.subscriptions.models import Entitlement, TenantEntitlementOverride
from apps.subscriptions.tests.utils import SubscriptionTestCase, make_tier, set_value, subscribe

KEY = 'catalogue.max_products'


class Rollback(Exception):
    pass


def worker(name):
    return LocMemCache('acme-test-entitlements-worker-' + name, {})


class CacheGenerationTests(SubscriptionTestCase):
    def setUp(self):
        super().setUp()
        self.worker_a, self.worker_b = worker('a'), worker('b')
        self.addCleanup(self.worker_a.clear)
        self.addCleanup(self.worker_b.clear)
        self.tier = make_tier()
        set_value(self.tier, KEY, limit=100)
        subscribe(self.tenant, self.tier)

    def on(self, cache):
        return mock.patch.object(resolver, 'cache', cache)

    def limit(self):
        return resolver.get_limit(self.tenant, KEY)

    def test_tier_change_on_one_worker_is_seen_by_another(self):
        with self.on(self.worker_a):
            self.assertEqual(self.limit(), 100)
        with self.on(self.worker_b):
            set_value(self.tier, KEY, limit=5)
        with self.on(self.worker_a):
            self.assertEqual(self.limit(), 5)

    def test_tenant_change_on_one_worker_is_seen_by_another(self):
        with self.on(self.worker_a):
            self.assertEqual(self.limit(), 100)
        with self.on(self.worker_b):
            TenantEntitlementOverride.objects.create(
                tenant=self.tenant, entitlement=Entitlement.objects.get(key=KEY), limit=7, note='ACME-TEST deal')
        with self.on(self.worker_a):
            self.assertEqual(self.limit(), 7)

    def test_explicit_invalidation_reaches_every_worker(self):
        with self.on(self.worker_a):
            self.assertEqual(self.limit(), 100)
        self.tier.values.filter(entitlement__key=KEY).update(limit=3)  # queryset update: no signal
        with self.on(self.worker_b):
            resolver.invalidate_tenant(self.tenant)
        with self.on(self.worker_a):
            self.assertEqual(self.limit(), 3)

    def test_rolled_back_tier_change_leaves_the_cache_correct(self):
        with self.on(self.worker_a):
            self.assertEqual(self.limit(), 100)
            with self.assertRaises(Rollback), transaction.atomic():
                set_value(self.tier, KEY, limit=5)
                self.assertEqual(self.limit(), 5)  # read (and cached) inside the doomed transaction
                raise Rollback()
            self.assertEqual(self.limit(), 100)
            # A later committed change is seen, not the rolled-back value cached above.
            set_value(self.tier, KEY, limit=9)
            self.assertEqual(self.limit(), 9)

    def test_rolled_back_tenant_change_leaves_the_cache_correct(self):
        with self.on(self.worker_a):
            self.assertEqual(self.limit(), 100)
            with self.assertRaises(Rollback), transaction.atomic():
                TenantEntitlementOverride.objects.create(
                    tenant=self.tenant, entitlement=Entitlement.objects.get(key=KEY), limit=7,
                    note='ACME-TEST deal')
                self.assertEqual(self.limit(), 7)
                raise Rollback()
            self.assertEqual(self.limit(), 100)
        with self.on(self.worker_b):
            self.assertEqual(self.limit(), 100)

    def test_one_tenants_change_does_not_touch_another_tenants_token(self):
        with self.on(self.worker_a):
            self.assertEqual(self.limit(), 100)
            before = resolver._tokens(self.tenant)
            other = mock.Mock(pk=self.tenant.pk + 1000, schema_name='acme_test_other')
            resolver.invalidate_tenant(other)
            self.assertEqual(resolver._tokens(self.tenant), before)
