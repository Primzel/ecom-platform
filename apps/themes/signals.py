"""Re-check store-tier theme pins when a subscription changes (connected from ThemesConfig.ready; apps.subscriptions is
not edited). Subscription changes enqueue `enforce_custom_theme_entitlements` after the transaction commits, so the
worker sees the new rows and nothing is queued for a rolled-back change.

- tier-level changes (a Tier, or the custom-themes row of a tier or the Entitlement itself) can affect many stores:
  enqueue a run for all stores;
- store-level changes (a TenantSubscription, or an override of custom-themes) enqueue a run for that store.

Receivers never raise: a broker outage is logged and the daily beat run catches up. No coalescing: the task is
idempotent and tier edits are rare admin actions; each tier-level change queues one run.
"""
import logging

from django.db import transaction
from django.db.models.signals import post_delete, post_save

logger = logging.getLogger(__name__)


def _feature_key():
    from apps.dashboard.store_themes.constants import FEATURE
    return FEATURE


def _enqueue(**kwargs):
    try:
        from apps.themes import tasks
        tasks.enforce_custom_theme_entitlements.delay(**kwargs)
    except Exception as error:  # noqa: BLE001
        logger.error('Could not queue custom theme entitlement enforcement (%s).', type(error).__name__)


def _after_commit(**kwargs):
    try:
        transaction.on_commit(lambda: _enqueue(**kwargs))
    except Exception as error:  # noqa: BLE001
        logger.error('Could not schedule custom theme entitlement enforcement (%s).', type(error).__name__)


def _is_feature(instance):
    """True unless the row is provably about another entitlement (when unsure, enforce: it is cheap and idempotent)."""
    try:
        entitlement = instance if hasattr(instance, 'key') else instance.entitlement
        return entitlement.key == _feature_key()
    except Exception:  # noqa: BLE001
        return True


def tier_changed(sender, instance, raw=False, **kwargs):
    if raw:
        return
    from apps.subscriptions.models import Tier
    if sender is not Tier and not _is_feature(instance):
        return
    _after_commit()


def tenant_changed(sender, instance, raw=False, **kwargs):
    if raw:
        return
    from apps.subscriptions.models import TenantSubscription
    if sender is not TenantSubscription and not _is_feature(instance):
        return
    _after_commit(tenant_id=instance.tenant_id)


def connect():
    from apps.subscriptions.models import (Entitlement, TenantEntitlementOverride, TenantSubscription, Tier,
                                           TierEntitlement)
    for sender in (Tier, TierEntitlement, Entitlement):
        for signal in (post_save, post_delete):
            signal.connect(tier_changed, sender=sender,
                           dispatch_uid=f'themes_tier_{sender.__name__}_{"save" if signal is post_save else "delete"}')
    for sender in (TenantSubscription, TenantEntitlementOverride):
        for signal in (post_save, post_delete):
            signal.connect(tenant_changed, sender=sender,
                           dispatch_uid=f'themes_tenant_{sender.__name__}_{"save" if signal is post_save else "delete"}')
