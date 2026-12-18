from django.db.models.signals import post_delete, post_save
from django.dispatch import receiver

from apps.subscriptions import resolver
from apps.subscriptions.models import (Entitlement, TenantEntitlementOverride, TenantSubscription, Tier,
                                       TierEntitlement)


@receiver([post_save, post_delete], sender=Tier, dispatch_uid='subs_tier_changed')
@receiver([post_save, post_delete], sender=TierEntitlement, dispatch_uid='subs_tier_value_changed')
@receiver([post_save, post_delete], sender=Entitlement, dispatch_uid='subs_entitlement_changed')
def _tier_changed(**kwargs):
    resolver.bump_generation()


@receiver([post_save, post_delete], sender=TenantSubscription, dispatch_uid='subs_subscription_changed')
@receiver([post_save, post_delete], sender=TenantEntitlementOverride, dispatch_uid='subs_override_changed')
def _tenant_changed(instance, **kwargs):
    resolver.invalidate_tenant(instance.tenant)


@receiver(post_save, sender=Tier, dispatch_uid='subs_new_tier_rows')
def _new_tier_rows(instance, created, raw=False, **kwargs):
    """A new tier gets one row per active key, with registry defaults (deny by default)."""
    if not created or raw:
        return
    from apps.subscriptions import registry
    from apps.subscriptions.sync import default_row_values
    for entitlement in Entitlement.objects.filter(is_active=True):
        definition = registry.get(entitlement.key)
        if definition is not None:
            TierEntitlement.objects.get_or_create(tier=instance, entitlement=entitlement,
                                                  defaults=default_row_values(definition))
