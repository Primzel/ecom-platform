from django.db.models.signals import post_delete, post_save
from django.dispatch import Signal, receiver

from apps.subscriptions import resolver
from apps.subscriptions.models import (Entitlement, TenantEntitlementOverride, TenantSubscription, Tier,
                                       TierEntitlement)


# Sent by TierMiddleware when it blocks a gated dashboard or admin path: kwargs `request` and `feature` (entitlement
# key). Other apps may listen to audit it; receivers must not raise.
feature_blocked = Signal()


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


# --- Limit guards: checked on every create, whatever the code path (dashboard, importers, admin, shell) ---
from django.contrib.auth import get_user_model  # noqa: E402
from django.db import connection  # noqa: E402
from django.db.models.signals import pre_save  # noqa: E402
from django_tenants.utils import get_public_schema_name, get_tenant_domain_model  # noqa: E402
from oscar.core.loading import get_model  # noqa: E402


def _current_tenant():
    tenant = getattr(connection, 'tenant', None)
    if tenant is None or tenant.schema_name == get_public_schema_name():
        return None
    return tenant


def _guard(key, instance, raw):
    from apps.subscriptions.guards import check_can_create
    if raw or not instance._state.adding:
        return
    tenant = _current_tenant()
    if tenant is not None:
        check_can_create(tenant, key)


def guard_product(sender, instance, raw=False, **kwargs):
    if instance.structure != sender.CHILD:
        _guard('catalogue.max_products', instance, raw)


def guard_category(sender, instance, raw=False, **kwargs):
    _guard('catalogue.max_categories', instance, raw)


def guard_staff_user(sender, instance, raw=False, **kwargs):
    from apps.subscriptions.guards import check_can_create
    if raw or not (instance.is_staff and instance.is_active):
        return
    if not instance._state.adding:
        before = sender.objects.filter(pk=instance.pk).values_list('is_staff', 'is_active').first()
        if before and before[0] and before[1]:
            return  # already counted
    tenant = _current_tenant()
    if tenant is not None:
        check_can_create(tenant, 'staff.max_users')


def guard_domain(sender, instance, raw=False, **kwargs):
    from apps.subscriptions.guards import check_can_create
    if raw or not instance._state.adding or instance.is_primary:
        return
    tenant = instance.tenant
    if tenant.schema_name != get_public_schema_name():
        check_can_create(tenant, 'domains.max_custom')


def connect_guards():
    pre_save.connect(guard_product, sender=get_model('catalogue', 'Product'), dispatch_uid='subs_guard_product')
    pre_save.connect(guard_category, sender=get_model('catalogue', 'Category'), dispatch_uid='subs_guard_category')
    pre_save.connect(guard_staff_user, sender=get_user_model(), dispatch_uid='subs_guard_staff')
    pre_save.connect(guard_domain, sender=get_tenant_domain_model(), dispatch_uid='subs_guard_domain')
