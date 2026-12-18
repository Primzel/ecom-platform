import datetime

from django.core.exceptions import ValidationError

from apps.subscriptions import services, status
from apps.subscriptions.models import Entitlement, SubscriptionEvent, TenantSubscription, Tier
from apps.subscriptions.tests.utils import TODAY, SubscriptionTestCase, make_tier, make_user, subscribe

DAY = datetime.timedelta(days=1)


class ServiceTests(SubscriptionTestCase):
    def setUp(self):
        super().setUp()
        self.admin = make_user('acme-test-admin', staff=True)
        self.tier = make_tier()

    def test_assign_tier_creates_then_changes_with_events_and_audit(self):
        with self.assertLogs('primzel.audit', 'INFO') as logs:
            sub = services.assign_tier(self.tenant, self.tier, TODAY + 30 * DAY, 'annual', self.admin)
        self.assertEqual(sub.grace_until, TODAY + 37 * DAY)
        line = logs.output[0]
        self.assertIn('subscription_audit action=tier_changed keys=- tenant={} actor_id={}'.format(
            self.tenant.schema_name, self.admin.pk), line)
        services.assign_tier(self.tenant, self.tier, TODAY + 60 * DAY, 'annual', self.admin)
        self.assertEqual(SubscriptionEvent.objects.filter(tenant_id=self.tenant.pk).first().action, 'renewed')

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
        with self.assertLogs('primzel.audit', 'INFO') as logs:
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
