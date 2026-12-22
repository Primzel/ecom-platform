"""Put the store on a plan with every gateway and feature on, through the audited subscriptions service."""
import datetime

from django.db import connection

from apps.sandbox.seeders.base import Seeder

TIER_SLUG = 'legacy'  # everything on, no limits; non-public (issue #65, Q1)
NOTE = 'seed_sandbox: sandbox store gets every feature for testing'


class PlanSeeder(Seeder):
    name = 'plan'

    def seed(self, ctx):
        from apps.subscriptions import services
        from apps.subscriptions.models import TenantSubscription, Tier
        tenant = connection.tenant
        tier = Tier.objects.get(slug=TIER_SLUG)
        period_end = datetime.date.today() + datetime.timedelta(days=365)
        current = TenantSubscription.objects.filter(tenant=tenant).select_related('tier').first()
        if current is None or current.tier_id != tier.pk or current.current_period_end < period_end - \
                datetime.timedelta(days=30) or current.suspended_at:
            if current is not None and current.suspended_at:
                services.unsuspend(current, None, NOTE)
            services.assign_tier(tenant, tier, period_end, TenantSubscription.ANNUAL, None, NOTE)
        ctx.manifest.add('plan', TIER_SLUG, 'Every gateway and feature on, no limits')

    # reset never changes the plan: subscription history is an audit trail.
