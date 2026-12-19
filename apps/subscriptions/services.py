"""Every change to a subscription or override goes through here: validated, evented, audited."""
import datetime
import logging

from django.core.exceptions import ValidationError
from django.db import transaction
from django.utils.translation import gettext as _
from django_tenants.utils import get_public_schema_name, get_tenant_model

from apps.subscriptions import registry, resolver, status
from apps.subscriptions.models import (SubscriptionEvent, SubscriptionSettings, TenantEntitlementOverride,
                                       TenantSubscription, Tier)

audit_log = logging.getLogger('primzel.audit')


def _actor(user):
    if user is None or not getattr(user, 'pk', None):
        return None, 'system'
    return user.pk, user.get_username()


def _require_text(value, field):
    if not (value or '').strip():
        raise ValidationError({field: _('This field is required.')})
    return value.strip()


def _record(tenant, action, actor, note='', keys=(), **details):
    actor_id, actor_label = _actor(actor)
    if keys:
        details['keys'] = sorted(keys)
    SubscriptionEvent.objects.create(tenant_id=tenant.pk, action=action, details=details, actor_id=actor_id,
                                     actor_label=actor_label, note=note)
    key_text = ','.join(sorted(keys)) or '-'
    schema_name = tenant.schema_name

    def after_commit():
        # Only a committed change is audited and flushed from the cache; a rollback leaves neither.
        audit_log.info('subscription_audit action=%s keys=%s tenant=%s actor_id=%s', action, key_text,
                       schema_name, actor_id or '-')
        resolver.invalidate_tenant(tenant)

    transaction.on_commit(after_commit)


def _override_values(override):
    if override is None:
        return None
    return {'enabled': override.enabled, 'limit': override.limit, 'unlimited': override.unlimited,
            'expires_at': override.expires_at.isoformat() if override.expires_at else None}


def _validate_override(entitlement, enabled, limit, unlimited, expires_at):
    errors = {}
    if entitlement.kind == registry.FEATURE:
        if limit:
            errors['limit'] = _('A feature has no limit.')
        if unlimited:
            errors['unlimited'] = _('A feature cannot be unlimited.')
    elif entitlement.kind == registry.LIMIT:
        if enabled:
            errors['enabled'] = _('A limit is not switched on or off; set a number or unlimited.')
        if unlimited and limit:
            errors['unlimited'] = _('Choose either a number or unlimited, not both.')
    if expires_at is not None and expires_at < status.today():
        errors['expires_at'] = _('The expiry date cannot be in the past.')
    if errors:
        raise ValidationError(errors)


def validate_values(entitlement, enabled=False, limit=0, unlimited=False, expires_at=None):
    """Raise ValidationError (keyed by field) if the values do not fit the entitlement's kind."""
    _validate_override(entitlement, enabled, limit or 0, unlimited, expires_at)


@transaction.atomic
def record_tier_edit(tier, actor, note, changes=None, fields=None):
    """An admin edited a tier: every store on it is affected, so each gets an event.

    `changes` maps entitlement key -> {'old': {...}, 'new': {...}}; `fields` maps tier field -> {'old', 'new'}.
    Call inside the transaction that saved the tier, so a rollback leaves no event or audit line.
    """
    note = _require_text(note, 'note')
    changes, fields = changes or {}, fields or {}
    for sub in TenantSubscription.objects.filter(tier=tier).select_related('tenant'):
        _record(sub.tenant, 'tier_edited', actor, note, keys=list(changes), tier=tier.slug, changes=changes,
                fields=fields)
    actor_id, _label = _actor(actor)
    key_text = ','.join(sorted(changes)) or '-'
    field_text = ','.join(sorted(fields)) or '-'
    slug = tier.slug

    def after_commit():
        # One tier-level line, even when no store is on the tier yet. The note is never logged.
        audit_log.info('subscription_audit action=tier_edited tier=%s keys=%s fields=%s actor_id=%s', slug,
                       key_text, field_text, actor_id or '-')
        resolver.bump_generation()

    transaction.on_commit(after_commit)


@transaction.atomic
def make_fallback(tier, actor, note):
    """Move the fallback role to `tier` (the old fallback is unticked first: one_fallback_tier stays satisfied).

    Stores with no subscription or an expired one resolve to the fallback, so each gets an event (they have no
    subscription row to hang it on, so the stores are found from the tenant table). One tier-level audit line,
    never carrying the note or the actor's name. A no-op if `tier` is already the fallback.
    """
    note = _require_text(note, 'note')
    locked = {t.pk: t for t in Tier.objects.select_for_update().order_by('pk')}
    current = next((t for t in locked.values() if t.is_fallback), None)
    if current is not None and current.pk == tier.pk:
        tier.is_fallback = True
        return tier
    old_slug = current.slug if current else ''
    if current is not None:
        current.is_fallback = False
        current.save(update_fields=['is_fallback', 'updated_at'])
    tier.is_fallback = True
    tier.save(update_fields=['is_fallback', 'updated_at'])

    day = status.today()
    subs = {s.tenant_id: s for s in TenantSubscription.objects.select_related('tier')}
    actor_id, actor_label = _actor(actor)
    events = []
    stores = get_tenant_model().objects.exclude(schema_name=get_public_schema_name())
    for tenant in stores:
        state = status.status_of(subs.get(tenant.pk), day)
        if state in (status.NONE, status.EXPIRED):
            events.append(SubscriptionEvent(
                tenant_id=tenant.pk, action='fallback_changed', actor_id=actor_id, actor_label=actor_label,
                note=note, details={'old_tier': old_slug, 'new_tier': tier.slug, 'status': state}))
    SubscriptionEvent.objects.bulk_create(events)
    new_slug = tier.slug

    def after_commit():
        audit_log.info('subscription_audit action=fallback_changed old_tier=%s new_tier=%s stores=%s actor_id=%s',
                       old_slug or '-', new_slug, len(events), actor_id or '-')
        resolver.bump_generation()

    transaction.on_commit(after_commit)
    return tier


@transaction.atomic
def assign_tier(tenant, tier, current_period_end, billing_cycle, actor, note=''):
    sub = TenantSubscription.objects.select_for_update().select_related('tier').filter(tenant=tenant).first()
    if sub is None:
        sub = TenantSubscription(tenant=tenant)
        action, old_slug = 'created', ''
    else:
        old_slug = sub.tier.slug
        action = 'renewed' if old_slug == tier.slug else 'tier_changed'
    sub.tier = tier
    sub.current_period_end = current_period_end
    sub.billing_cycle = billing_cycle
    sub.grace_until = None  # recomputed from the tier's grace_days
    sub.save()
    _record(tenant, action, actor, note, old_tier=old_slug, new_tier=tier.slug,
            current_period_end=current_period_end.isoformat())
    return sub


@transaction.atomic
def extend_grace(subscription, until, actor, note):
    note = _require_text(note, 'note')
    if until is None or until <= status.today():
        raise ValidationError({'until': _('Choose a date after today.')})
    subscription.grace_until = until
    subscription.save(update_fields=['grace_until', 'updated_at'])
    _record(subscription.tenant, 'grace_extended', actor, note, grace_until=until.isoformat())


@transaction.atomic
def suspend(subscription, actor, reason):
    reason = _require_text(reason, 'reason')
    subscription.suspended_at = datetime.datetime.now()
    subscription.suspended_reason = reason
    subscription.save(update_fields=['suspended_at', 'suspended_reason', 'updated_at'])
    _record(subscription.tenant, 'suspended', actor, reason)


@transaction.atomic
def unsuspend(subscription, actor, note):
    note = _require_text(note, 'note')
    subscription.suspended_at = None
    subscription.save(update_fields=['suspended_at', 'updated_at'])
    _record(subscription.tenant, 'unsuspended', actor, note)


@transaction.atomic
def set_override(tenant, entitlement, actor, note, enabled=False, limit=0, unlimited=False, expires_at=None):
    note = _require_text(note, 'note')
    _validate_override(entitlement, enabled, limit or 0, unlimited, expires_at)
    actor_id, actor_label = _actor(actor)
    old = _override_values(TenantEntitlementOverride.objects.select_for_update().filter(
        tenant=tenant, entitlement=entitlement).first())
    override, created = TenantEntitlementOverride.objects.update_or_create(
        tenant=tenant, entitlement=entitlement,
        defaults={'enabled': enabled, 'limit': limit or 0, 'unlimited': unlimited, 'expires_at': expires_at,
                  'note': note, 'created_by_id': actor_id, 'created_by_label': actor_label})
    _record(tenant, 'override_set', actor, note, keys=[entitlement.key],
            action_kind='created' if created else 'updated', old=old, new=_override_values(override))
    return override


@transaction.atomic
def remove_override(override, actor, note):
    note = _require_text(note, 'note')
    tenant, key = override.tenant, override.entitlement.key
    old = _override_values(override)
    override.delete()
    _record(tenant, 'override_removed', actor, note, keys=[key], old=old)


def needs_attention():
    """Stores ending soon, in grace, expired (not suspended), or with no subscription."""
    day = status.today()
    horizon = day + datetime.timedelta(days=SubscriptionSettings.load().alert_days_before_end)
    rows = []
    tenants = get_tenant_model().objects.exclude(schema_name=get_public_schema_name()).order_by('name')
    subs = {s.tenant_id: s for s in TenantSubscription.objects.select_related('tier')}
    for tenant in tenants:
        sub = subs.get(tenant.pk)
        state = status.status_of(sub, day)
        if state in (status.GRACE, status.EXPIRED, status.NONE) or (
                state in (status.ACTIVE, status.TRIAL) and sub.current_period_end <= horizon):
            rows.append({'tenant': tenant, 'subscription': sub, 'status': state})
    return rows
