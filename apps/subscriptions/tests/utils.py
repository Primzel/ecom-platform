"""Helpers for subscription tests. All data is obviously fake (ACME-TEST)."""
import datetime
from unittest import mock

from django.core.cache import cache
from django.test import override_settings

from apps.dashboard.configurable_menu.tests.utils import TenantTestCase, make_category, make_product, make_user  # noqa: F401
from apps.subscriptions.models import Entitlement, TenantSubscription, Tier, TierEntitlement

TODAY = datetime.date(2030, 6, 15)


class SubscriptionTestCase(TenantTestCase):
    def setUp(self):
        super().setUp()
        strict = override_settings(SUBSCRIPTIONS_STRICT_KEYS=True)
        strict.enable()
        self.addCleanup(strict.disable)
        cache.clear()
        self.addCleanup(cache.clear)
        patcher = patch_today(TODAY)
        patcher.start()
        self.addCleanup(patcher.stop)


def patch_today(day):
    return mock.patch('apps.subscriptions.status.today', return_value=day)


def make_tier(slug='acme-test-tier', **fields):
    fields.setdefault('name', 'ACME-TEST {}'.format(slug))
    tier = Tier.objects.create(slug=slug, **fields)
    # New tiers deny everything; let tests create staff users. Guard tests set their own staff limit.
    set_value(tier, 'staff.max_users', unlimited=True)
    return tier


def set_value(tier, key, enabled=False, limit=0, unlimited=False):
    row, _ = TierEntitlement.objects.update_or_create(
        tier=tier, entitlement=Entitlement.objects.get(key=key),
        defaults={'enabled': enabled, 'limit': limit, 'unlimited': unlimited})
    return row


def subscribe(tenant, tier, period_end=TODAY + datetime.timedelta(days=30), grace_until=None, **fields):
    TenantSubscription.objects.filter(tenant=tenant).delete()
    return TenantSubscription.objects.create(tenant=tenant, tier=tier, current_period_end=period_end,
                                             grace_until=grace_until, **fields)
