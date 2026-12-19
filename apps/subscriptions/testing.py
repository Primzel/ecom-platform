import datetime


def put_on_unlimited_tier(tenant):
    """For other apps' tests: put the test tenant on the seeded Legacy tier (everything on, unlimited)."""
    from django.core.cache import cache

    from apps.subscriptions.models import TenantSubscription, Tier
    TenantSubscription.objects.update_or_create(tenant=tenant, defaults={
        'tier': Tier.objects.get(slug='legacy'),
        'current_period_end': datetime.date(2099, 1, 1),
        'grace_until': datetime.date(2099, 1, 8),
        'suspended_at': None,
    })
    cache.clear()
