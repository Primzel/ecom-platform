import datetime

from django.db import IntegrityError, transaction
from django.test import TestCase

from apps.subscriptions.models import (Entitlement, SubscriptionEvent, SubscriptionSettings, Tier,
                                       TierEntitlement)
from apps.subscriptions.registry import FEATURE, LIMIT


class ModelTests(TestCase):
    def setUp(self):
        self.feature = Entitlement.objects.create(key='acme-test.feature', kind=FEATURE, label='F', group='G')
        self.limit = Entitlement.objects.create(key='acme-test.limit', kind=LIMIT, label='L', group='G')
        self.tier = Tier.objects.create(name='ACME-TEST Tier', slug='acme-test-tier')

    def test_value_by_kind(self):
        self.assertIs(TierEntitlement(tier=self.tier, entitlement=self.feature, enabled=True).value(), True)
        self.assertEqual(TierEntitlement(tier=self.tier, entitlement=self.limit, limit=5).value(), 5)
        self.assertIsNone(TierEntitlement(tier=self.tier, entitlement=self.limit, limit=5, unlimited=True).value())

    def test_blank_limit_row_is_zero_not_unlimited(self):
        self.assertEqual(TierEntitlement(tier=self.tier, entitlement=self.limit).value(), 0)

    def test_only_one_fallback_tier(self):
        Tier.objects.filter(is_fallback=True).update(is_fallback=False)
        Tier.objects.create(name='ACME-TEST A', slug='acme-test-a', is_fallback=True)
        with self.assertRaises(IntegrityError), transaction.atomic():
            Tier.objects.create(name='ACME-TEST B', slug='acme-test-b', is_fallback=True)

    def test_event_is_append_only(self):
        event = SubscriptionEvent(tenant_id=1, action='migrated', actor_label='system')
        event.save()
        event.note = 'changed'
        with self.assertRaises(ValueError):
            event.save()
        with self.assertRaises(ValueError):
            event.delete()

    def test_settings_singleton(self):
        first = SubscriptionSettings.load()
        first.upgrade_url = 'https://example.test/pricing'
        first.save()
        self.assertEqual(SubscriptionSettings.load().upgrade_url, 'https://example.test/pricing')
        self.assertEqual(SubscriptionSettings.objects.count(), 1)

    def test_grace_until_defaults_from_tier(self):
        from apps.subscriptions.models import TenantSubscription
        sub = TenantSubscription(tier=Tier(grace_days=7), current_period_end=datetime.date(2030, 1, 1))
        sub.fill_grace_until()
        self.assertEqual(sub.grace_until, datetime.date(2030, 1, 8))
