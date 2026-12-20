import logging
import uuid
from dataclasses import dataclass, field

from django.conf import settings
from django.core.cache import cache
from django.core.exceptions import ImproperlyConfigured
from django.db import transaction
from django_tenants.utils import get_public_schema_name

from apps.subscriptions import registry, status

logger = logging.getLogger('primzel.subscriptions')

CACHE_TTL = 300


@dataclass(frozen=True)
class Entitlements:
    status: str
    tier_name: str = ''
    tier_slug: str = ''
    current_period_end: object = None
    grace_until: object = None
    values: dict = field(default_factory=dict)

    def has_feature(self, key):
        if not _known(key, registry.FEATURE):
            return False
        return bool(self.values.get(key))

    def limit(self, key):
        if not _known(key, registry.LIMIT):
            return 0
        return self.values.get(key, 0)


def _known(key, kind):
    definition = registry.get(key)
    if definition is not None and definition.kind == kind:
        return True
    if getattr(settings, 'SUBSCRIPTIONS_STRICT_KEYS', False):
        raise ImproperlyConfigured('Unknown {} entitlement: {}'.format(kind, key))
    return False


def _tokens(tenant):
    """(every-store token, this store's token), read from the database: one primary-key query.

    A token is None until its scope first changes. The cache is per process (LocMemCache, one per gunicorn
    worker), so these database tokens, not cache deletes, are what make every worker drop a stale entry.
    """
    from apps.subscriptions.models import EntitlementsVersion
    rows = dict(EntitlementsVersion.objects.filter(
        scope__in=[EntitlementsVersion.ALL_STORES, tenant.pk]).values_list('scope', 'token'))
    return rows.get(EntitlementsVersion.ALL_STORES), rows.get(tenant.pk)


def _cache_key(schema_name):
    # Bump the version if the cached value changes shape (old pickles would lack fields).
    return 'entitlements:v2:{}'.format(schema_name)


def _usage_key(schema_name):
    return 'entitlements:usage:{}'.format(schema_name)


def _new_token(scope):
    """Replace the scope's token in the current transaction (an upsert: safe when two first changes race)."""
    from apps.subscriptions.models import EntitlementsVersion
    EntitlementsVersion.objects.bulk_create([EntitlementsVersion(scope=scope, token=uuid.uuid4())],
                                            update_conflicts=True, unique_fields=['scope'], update_fields=['token'])


def bump_generation():
    """Every store's cached values are stale (a tier or entitlement changed). Call inside the change's
    transaction: other processes see it when the change commits, and not at all if it rolls back."""
    from apps.subscriptions.models import EntitlementsVersion
    _new_token(EntitlementsVersion.ALL_STORES)


def invalidate_tenant(tenant):
    """One store's cached values are stale (its subscription or overrides changed). Call inside the change's
    transaction. This process's own entries are also dropped once the change commits, to free them early."""
    _new_token(tenant.pk)
    schema_name = tenant.schema_name

    def drop_local():
        cache.delete_many([_cache_key(schema_name), _usage_key(schema_name)])

    transaction.on_commit(drop_local)


def _unrestricted():
    return Entitlements(status=status.PUBLIC, values={
        d.key: (True if d.kind == registry.FEATURE else None) for d in registry.all_definitions()})


def get_entitlements(tenant):
    if tenant.schema_name == get_public_schema_name():
        return _unrestricted()
    # Tokens are read before the values, so an entry is never labelled with a token newer than its values.
    tokens = _tokens(tenant)
    key = _cache_key(tenant.schema_name)
    cached = cache.get(key)
    if isinstance(cached, tuple) and len(cached) == 2 and cached[0] == tokens:
        return cached[1]
    result = _resolve(tenant)
    cache.set(key, (tokens, result), CACHE_TTL)
    return result


def _resolve(tenant):
    from apps.subscriptions.models import TenantEntitlementOverride, TenantSubscription, Tier, TierEntitlement
    day = status.today()
    sub = TenantSubscription.objects.select_related('tier').filter(tenant_id=tenant.pk).first()
    state = status.status_of(sub, day)
    values = {d.key: d.default for d in registry.all_definitions()}

    if state == status.SUSPENDED:
        values = {d.key: (False if d.kind == registry.FEATURE else 0) for d in registry.all_definitions()}
        return Entitlements(state, sub.tier.name, sub.tier.slug, sub.current_period_end, sub.grace_until, values)

    use_overrides = state not in (status.EXPIRED, status.NONE)
    tier = sub.tier if use_overrides else Tier.fallback()
    if tier is None:
        logger.error('no fallback tier configured; schema=%s gets registry defaults', tenant.schema_name)
    if tier is not None:
        rows = TierEntitlement.objects.filter(tier=tier, entitlement__is_active=True).select_related('entitlement')
        for row in rows:
            if row.entitlement.key in values:
                values[row.entitlement.key] = row.value()
    if use_overrides:
        overrides = TenantEntitlementOverride.objects.filter(
            tenant_id=tenant.pk, entitlement__is_active=True).select_related('entitlement')
        for override in overrides:
            if override.is_live(day) and override.entitlement.key in values:
                values[override.entitlement.key] = override.value()
    return Entitlements(
        status=state, tier_name=tier.name if tier else '', tier_slug=tier.slug if tier else '',
        current_period_end=sub.current_period_end if sub else None,
        grace_until=sub.grace_until if sub else None, values=values)


def has_feature(tenant, key):
    return get_entitlements(tenant).has_feature(key)


def get_limit(tenant, key):
    return get_entitlements(tenant).limit(key)
