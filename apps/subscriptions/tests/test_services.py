import datetime

from django.core.exceptions import ValidationError
from django.db import transaction

from apps.subscriptions import services, status
from apps.subscriptions import resolver
from apps.subscriptions.models import (Entitlement, SubscriptionEvent, SubscriptionSettings, TenantSubscription,
                                       Tier)
from apps.subscriptions.tests.utils import TODAY, SubscriptionTestCase, make_tier, make_user, subscribe

DAY = datetime.timedelta(days=1)


class ServiceTests(SubscriptionTestCase):
    def setUp(self):
        super().setUp()
        self.admin = make_user('acme-test-admin', staff=True)
        self.tier = make_tier()

    def test_assign_tier_creates_then_changes_with_events_and_audit(self):
        TenantSubscription.objects.filter(tenant=self.tenant).delete()
        with self.assertLogs('primzel.audit', 'INFO') as logs, self.captureOnCommitCallbacks(execute=True):
            sub = services.assign_tier(self.tenant, self.tier, TODAY + 30 * DAY, 'annual', self.admin)
        self.assertEqual(sub.grace_until, TODAY + 37 * DAY)
        line = logs.output[0]
        self.assertIn('subscription_audit action=created keys=- tenant={} actor_id={}'.format(
            self.tenant.schema_name, self.admin.pk), line)
        event = SubscriptionEvent.objects.filter(tenant_id=self.tenant.pk).first()
        self.assertEqual((event.action, event.details['old_tier'], event.details['new_tier']),
                         ('created', '', self.tier.slug))
        services.assign_tier(self.tenant, self.tier, TODAY + 60 * DAY, 'annual', self.admin)
        self.assertEqual(SubscriptionEvent.objects.filter(tenant_id=self.tenant.pk).first().action, 'renewed')
        services.assign_tier(self.tenant, make_tier('acme-test-other'), TODAY + 60 * DAY, 'annual', self.admin)
        self.assertEqual(SubscriptionEvent.objects.filter(tenant_id=self.tenant.pk).first().action, 'tier_changed')

    def test_extend_grace_needs_future_date_and_note(self):
        sub = subscribe(self.tenant, self.tier, period_end=TODAY - 10 * DAY, grace_until=TODAY - DAY)
        with self.assertRaises(ValidationError):
            services.extend_grace(sub, TODAY, self.admin, 'ACME-TEST')
        with self.assertRaises(ValidationError):
            services.extend_grace(sub, TODAY + 5 * DAY, self.admin, '  ')
        services.extend_grace(sub, TODAY + 5 * DAY, self.admin, 'ACME-TEST promise to pay')
        sub.refresh_from_db()
        self.assertEqual(status.status_of(sub), status.GRACE)
        self.assertEqual(SubscriptionEvent.objects.filter(tenant_id=self.tenant.pk).first().action, 'grace_extended')

    def test_suspend_and_unsuspend(self):
        sub = subscribe(self.tenant, self.tier)
        with self.assertRaises(ValidationError):
            services.suspend(sub, self.admin, '')
        services.suspend(sub, self.admin, 'ACME-TEST unpaid')
        self.assertEqual(status.status_of(TenantSubscription.objects.get(pk=sub.pk)), status.SUSPENDED)
        services.unsuspend(sub, self.admin, 'ACME-TEST paid')
        self.assertIsNone(TenantSubscription.objects.get(pk=sub.pk).suspended_at)

    def test_overrides(self):
        subscribe(self.tenant, self.tier)
        products = Entitlement.objects.get(key='catalogue.max_products')
        with self.assertRaises(ValidationError):
            services.set_override(self.tenant, products, self.admin, '', limit=10)
        override = services.set_override(self.tenant, products, self.admin, 'ACME-TEST deal', limit=10,
                                          expires_at=TODAY + 90 * DAY)
        self.assertEqual(override.created_by_id, self.admin.pk)
        services.remove_override(override, self.admin, 'ACME-TEST ended')
        actions = list(SubscriptionEvent.objects.filter(tenant_id=self.tenant.pk).values_list('action', flat=True))
        self.assertEqual(actions[:2], ['override_removed', 'override_set'])

    def test_audit_never_logs_notes(self):
        sub = subscribe(self.tenant, self.tier)
        with self.assertLogs('primzel.audit', 'INFO') as logs, self.captureOnCommitCallbacks(execute=True):
            services.suspend(sub, self.admin, 'ACME-TEST secret reason')
        self.assertNotIn('secret', ''.join(logs.output))

    def _attention_rows(self):
        # The test database also holds the pre-existing stores; only look at this test's tenant.
        return [r for r in services.needs_attention() if r['tenant'].pk == self.tenant.pk]

    def test_needs_attention(self):
        subscribe(self.tenant, self.tier, period_end=TODAY + 3 * DAY)
        rows = self._attention_rows()
        self.assertEqual([r['tenant'].pk for r in rows], [self.tenant.pk])
        TenantSubscription.objects.filter(tenant=self.tenant).update(current_period_end=TODAY + 60 * DAY,
                                                                     grace_until=TODAY + 67 * DAY)
        self.assertEqual(self._attention_rows(), [])
        TenantSubscription.objects.filter(tenant=self.tenant).delete()
        self.assertEqual(self._attention_rows()[0]['status'], status.NONE)

    def test_rolled_back_change_leaves_no_audit_line_or_event(self):
        sub = subscribe(self.tenant, self.tier)

        class Boom(Exception):
            pass

        with self.assertNoLogs('primzel.audit', 'INFO'), self.captureOnCommitCallbacks(execute=True):
            with self.assertRaises(Boom):
                with transaction.atomic():
                    services.suspend(sub, self.admin, 'ACME-TEST unpaid')
                    raise Boom()
        self.assertFalse(SubscriptionEvent.objects.filter(tenant_id=self.tenant.pk).exists())

    def test_assign_tier_event_details_note_and_actor(self):
        other = make_tier('acme-test-other')
        services.assign_tier(self.tenant, self.tier, TODAY + 30 * DAY, 'annual', self.admin)
        services.assign_tier(self.tenant, other, TODAY + 30 * DAY, 'annual', self.admin, note='ACME-TEST upgrade')
        event = SubscriptionEvent.objects.filter(tenant_id=self.tenant.pk).first()
        self.assertEqual(event.action, 'tier_changed')
        self.assertEqual(event.details['old_tier'], self.tier.slug)
        self.assertEqual(event.details['new_tier'], other.slug)
        self.assertEqual(event.note, 'ACME-TEST upgrade')
        self.assertEqual(event.actor_label, self.admin.get_username())
        self.assertEqual(event.actor_id, self.admin.pk)

    def test_failed_validation_leaves_no_event_or_audit_line(self):
        sub = subscribe(self.tenant, self.tier, period_end=TODAY - 10 * DAY, grace_until=TODAY - DAY)
        with self.assertNoLogs('primzel.audit', 'INFO'), self.captureOnCommitCallbacks(execute=True):
            with self.assertRaises(ValidationError):
                services.extend_grace(sub, TODAY + 5 * DAY, self.admin, ' ')
        self.assertFalse(SubscriptionEvent.objects.filter(tenant_id=self.tenant.pk).exists())

    def test_override_events_record_values(self):
        subscribe(self.tenant, self.tier)
        products = Entitlement.objects.get(key='catalogue.max_products')
        services.set_override(self.tenant, products, self.admin, 'ACME-TEST deal', limit=10,
                              expires_at=TODAY + 90 * DAY)
        created = SubscriptionEvent.objects.filter(tenant_id=self.tenant.pk).first()
        self.assertEqual(created.details['action_kind'], 'created')
        self.assertIsNone(created.details['old'])
        self.assertEqual(created.details['new'], {'enabled': False, 'limit': 10, 'unlimited': False,
                                                  'expires_at': (TODAY + 90 * DAY).isoformat()})
        override = services.set_override(self.tenant, products, self.admin, 'ACME-TEST more', unlimited=True)
        updated = SubscriptionEvent.objects.filter(tenant_id=self.tenant.pk).first()
        self.assertEqual(updated.details['action_kind'], 'updated')
        self.assertEqual(updated.details['old']['limit'], 10)
        self.assertTrue(updated.details['new']['unlimited'])
        services.remove_override(override, self.admin, 'ACME-TEST ended')
        removed = SubscriptionEvent.objects.filter(tenant_id=self.tenant.pk).first()
        self.assertEqual(removed.details['keys'], [products.key])
        self.assertTrue(removed.details['old']['unlimited'])

    def test_set_override_validation(self):
        feature = Entitlement.objects.get(key='dashboard.banners')
        limit = Entitlement.objects.get(key='catalogue.max_products')
        cases = [
            (feature, {'enabled': True, 'limit': 5}, 'limit'),
            (feature, {'enabled': True, 'unlimited': True}, 'unlimited'),
            (limit, {'enabled': True}, 'enabled'),
            (limit, {'limit': 5, 'unlimited': True}, 'unlimited'),
            (feature, {'enabled': True, 'expires_at': TODAY - DAY}, 'expires_at'),
        ]
        for entitlement, kwargs, field in cases:
            with self.subTest(key=entitlement.key, field=field):
                with self.assertRaises(ValidationError) as ctx:
                    services.set_override(self.tenant, entitlement, self.admin, 'ACME-TEST', **kwargs)
                self.assertIn(field, ctx.exception.message_dict)
        self.assertFalse(SubscriptionEvent.objects.filter(tenant_id=self.tenant.pk).exists())

    def _attention_status(self):
        rows = self._attention_rows()
        return rows[0]['status'] if rows else None

    def test_needs_attention_by_state(self):
        subscribe(self.tenant, self.tier, period_end=TODAY - 2 * DAY, grace_until=TODAY + 3 * DAY)
        self.assertEqual(self._attention_status(), status.GRACE)
        subscribe(self.tenant, self.tier, period_end=TODAY - 20 * DAY, grace_until=TODAY - 5 * DAY)
        self.assertEqual(self._attention_status(), status.EXPIRED)
        subscribe(self.tenant, self.tier, period_end=TODAY - 20 * DAY, grace_until=TODAY - 5 * DAY,
                  suspended_at=datetime.datetime(2030, 6, 1))
        self.assertEqual(self._attention_rows(), [])

    def test_needs_attention_alert_window_edge(self):
        days = SubscriptionSettings.load().alert_days_before_end
        subscribe(self.tenant, self.tier, period_end=TODAY + days * DAY)
        self.assertEqual(len(self._attention_rows()), 1)
        subscribe(self.tenant, self.tier, period_end=TODAY + (days + 1) * DAY)
        self.assertEqual(self._attention_rows(), [])


class MakeFallbackTests(SubscriptionTestCase):
    def setUp(self):
        super().setUp()
        self.admin = make_user('acme-test-admin', staff=True)
        self.tier = make_tier('acme-test-new-fallback')
        self.old = Tier.fallback()
        TenantSubscription.objects.filter(tenant=self.tenant).delete()

    def _fallbacks(self):
        return list(Tier.objects.filter(is_fallback=True).values_list('pk', flat=True))

    def test_moves_the_fallback_role_leaving_exactly_one(self):
        services.make_fallback(self.tier, self.admin, 'ACME-TEST move')
        self.assertEqual(self._fallbacks(), [self.tier.pk])
        self.assertFalse(Tier.objects.get(pk=self.old.pk).is_fallback)

    def test_is_a_no_op_when_already_the_fallback(self):
        with self.assertNoLogs('primzel.audit', 'INFO'), self.captureOnCommitCallbacks(execute=True):
            services.make_fallback(self.old, self.admin, 'ACME-TEST nothing')
        self.assertEqual(self._fallbacks(), [self.old.pk])
        self.assertFalse(SubscriptionEvent.objects.filter(action='fallback_changed').exists())

    def test_note_is_required(self):
        with self.assertRaises(ValidationError):
            services.make_fallback(self.tier, self.admin, ' ')
        self.assertEqual(self._fallbacks(), [self.old.pk])

    def test_writes_an_event_and_one_audit_line_without_the_note(self):
        with self.assertLogs('primzel.audit', 'INFO') as logs, self.captureOnCommitCallbacks(execute=True):
            services.make_fallback(self.tier, self.admin, 'ACME-TEST secret reason')
        event = SubscriptionEvent.objects.get(tenant_id=self.tenant.pk, action='fallback_changed')
        self.assertEqual((event.details['old_tier'], event.details['new_tier'], event.note),
                         (self.old.slug, self.tier.slug, 'ACME-TEST secret reason'))
        self.assertEqual(event.actor_id, self.admin.pk)
        lines = [line for line in logs.output if 'action=fallback_changed' in line]
        self.assertEqual(len(lines), 1)
        text = ''.join(logs.output)
        self.assertIn(self.tier.slug, lines[0])
        self.assertNotIn('secret', text)
        self.assertNotIn('acme-test-admin', text)

    def test_stores_on_a_live_subscription_get_no_event(self):
        subscribe(self.tenant, make_tier('acme-test-paid'))
        services.make_fallback(self.tier, self.admin, 'ACME-TEST move')
        self.assertFalse(SubscriptionEvent.objects.filter(tenant_id=self.tenant.pk, action='fallback_changed').exists())

    def test_expired_store_gets_an_event(self):
        subscribe(self.tenant, make_tier('acme-test-paid'), period_end=TODAY - 10 * DAY, grace_until=TODAY - DAY)
        services.make_fallback(self.tier, self.admin, 'ACME-TEST move')
        self.assertTrue(SubscriptionEvent.objects.filter(tenant_id=self.tenant.pk, action='fallback_changed').exists())

    def test_store_without_a_subscription_resolves_to_the_new_fallback(self):
        self.assertEqual(resolver.get_entitlements(self.tenant).tier_slug, self.old.slug)
        with self.captureOnCommitCallbacks(execute=True):
            services.make_fallback(self.tier, self.admin, 'ACME-TEST move')
        self.assertEqual(resolver.get_entitlements(self.tenant).tier_slug, self.tier.slug)

    def test_rollback_leaves_the_old_fallback_and_no_event(self):
        try:
            with transaction.atomic():
                services.make_fallback(self.tier, self.admin, 'ACME-TEST move')
                raise RuntimeError
        except RuntimeError:
            pass
        self.assertEqual(self._fallbacks(), [self.old.pk])
        self.assertFalse(SubscriptionEvent.objects.filter(action='fallback_changed').exists())
