"""Platform operations on store-uploaded themes: the incident kill switch (takedown) and store offboarding
(purge_store). Public schema only, platform permission only, synchronous (never through the themes worker), and every
step is audited with names, versions, schema names and ids only (IR-4, AU-2, AU-12, MP-6; GDPR/CCPA erasure).

takedown(version): pull a live store theme version now.
1. system re-pin: every store pinned to it moves to the pin's previous version when that is an approved, allowed
   platform or partner version, else the pin is cleared (platform templates); a pin whose *previous* version is the one
   taken down loses that previous version (rollback can't bring it back);
2. the version is revoked (the reason is kept as its review note);
3. its published assets are removed from the asset target;
4. this process's compiled-template cache is cleared. Web processes re-read the pin on every request and only ever
   preview or sandbox non-revoked versions, so they stop rendering it on their next request; renders outside a request
   (emails) may keep a fallback for up to loader.OUTSIDE_REQUEST_MEMO_SECONDS (30 s). Compiled templates are keyed by
   content and never served for a version the resolver no longer picks.

purge_store(tenant): the offboarding / erasure step that must run before a store (tenant) is deleted: Theme.owner_tenant
and ThemeUploadJob.tenant are PROTECT on purpose, so a tenant delete fails until this has run. It unpins, revokes and
deletes the store's own themes, versions and upload jobs, and removes their packages (theme store), published assets
and quarantined uploads through the storage APIs. Platform and partner themes, and every other store's rows and files,
are never touched.
"""
import logging
import shutil
from dataclasses import dataclass, field

from django.core.exceptions import PermissionDenied
from django.db import transaction
from django.db.models import Q
from django.utils import timezone

from apps.themes import compiled_cache, services
from apps.themes.audit import audit
from apps.themes.cache import get_cache
from apps.themes.errors import NotAllowed, ThemeError
from apps.themes.models import TenantThemeAllowance, TenantThemePin, Theme, ThemeUploadJob, ThemeVersion
from apps.themes.quarantine import get_quarantine
from apps.themes.store import get_store

logger = logging.getLogger(__name__)

MAX_REASON_CHARS = 5000
_TRUSTED_TIERS = (Theme.TIER_PLATFORM, Theme.TIER_PARTNER)


def _require_platform_operator(user, action, target_id=None, schema=None):
    """Public schema only; an active superuser, or active staff holding themes.review_store_theme."""
    from apps.themes.store_services import REVIEW_PERM
    allowed = (services._is_public() and user is not None and getattr(user, 'is_authenticated', False)
               and getattr(user, 'is_active', False)
               and (getattr(user, 'is_superuser', False)
                    or (getattr(user, 'is_staff', False) and user.has_perm(REVIEW_PERM))))
    if not allowed:
        audit(action, user=user, result='denied', target_id=target_id, schema=schema)
        raise PermissionDenied


def _platform_target(pin):
    """The pin's previous version when it can carry the store now (approved, allowed, platform or partner), else None."""
    previous = pin.previous_version
    if previous is None or previous.theme.tier not in _TRUSTED_TIERS or not previous.is_approved:
        return None
    if not TenantThemeAllowance.objects.filter(tenant_id=pin.tenant_id, theme_id=previous.theme_id).exists():
        return None
    return previous


def _drop_local_cache(theme_version):
    """Best effort: this instance's unpacked copy (other instances' copies are never served for a revoked version)."""
    try:
        folder = get_cache().root / theme_version.theme.name / theme_version.version
        if folder.is_dir() and not folder.is_symlink():
            shutil.rmtree(folder, ignore_errors=True)
    except Exception:  # never fail an incident response on a cache folder
        logger.warning('Could not remove the cached copy of theme version %s.', theme_version.pk)


@dataclass
class TakedownResult:
    version_id: int
    repinned: list = field(default_factory=list)   # [(schema, 'moved'|'cleared'|'previous_cleared', to_version)]
    assets_removed: bool = False


def takedown(version, *, user, reason):
    """Pull a store-tier version everywhere, now. See the module docstring. Returns a TakedownResult."""
    version_id = getattr(version, 'pk', version)
    _require_platform_operator(user, 'takedown', target_id=version_id if version_id is not None else 'invalid')
    reason = reason.strip() if isinstance(reason, str) else ''
    if not reason or len(reason) > MAX_REASON_CHARS:
        audit('takedown', user=user, result='invalid', target_id=version_id)
        raise NotAllowed(f'A reason of 1 to {MAX_REASON_CHARS} characters is required for a takedown.')
    result = TakedownResult(version_id=version_id)
    events = []
    with transaction.atomic():
        locked = (ThemeVersion.objects.select_for_update(of=('self',)).select_related('theme', 'theme__owner_tenant')
                  .filter(pk=version_id).first())
        if locked is None or locked.theme.tier != Theme.TIER_STORE:
            audit('takedown', user=user, result='denied', target_id=version_id)
            raise NotAllowed('Only a store theme version can be taken down.')
        pins = (TenantThemePin.objects.select_for_update(of=('self',))
                .select_related('tenant', 'version__theme', 'previous_version__theme')
                .filter(Q(version=locked) | Q(previous_version=locked)).order_by('pk'))
        for pin in pins:
            schema = pin.tenant.schema_name
            if pin.version_id == locked.pk:
                target = _platform_target(pin)
                if target is None:
                    pin.delete()
                    events.append((schema, 'cleared', None))
                else:
                    pin.version, pin.previous_version = target, None
                    pin.changed_by_id = getattr(user, 'pk', None)
                    pin.lock_version += 1
                    pin.save()
                    events.append((schema, 'moved', target))
            else:
                pin.previous_version = None
                pin.lock_version += 1
                pin.save()
                events.append((schema, 'previous_cleared', None))
        locked.status = ThemeVersion.STATUS_REVOKED
        locked.review_note = reason
        locked.reviewed_at = timezone.now()
        locked.reviewed_by_id = getattr(user, 'pk', None)
        locked.save(update_fields=['status', 'review_note', 'reviewed_at', 'reviewed_by_id'])
    owner = locked.theme.owner_tenant
    for schema, outcome, target in events:
        audit('takedown_repin', theme=locked.theme.name, version=locked.version, user=user, schema=schema,
              reason=outcome, to_theme=target.theme.name if target else '-',
              to_version=target.version if target else '-', target_id=version_id)
        result.repinned.append((schema, outcome, target.version if target else None))
    audit('takedown', theme=locked.theme.name, version=locked.version, user=user,
          schema=getattr(owner, 'schema_name', None), target_id=version_id, reason='revoked')
    try:
        services.unpublish_assets(locked, user=user, reason='takedown')
        result.assets_removed = True
    except ThemeError:
        logger.warning('Takedown of theme version %s: the published assets could not be removed; run it again.',
                       version_id)
    compiled_cache.clear()
    _drop_local_cache(locked)
    return result


@dataclass
class PurgePlan:
    schema: str
    versions: list = field(default_factory=list)      # [(theme name, version)]
    jobs: list = field(default_factory=list)          # [job id]
    quarantine_keys: list = field(default_factory=list)
    pin: str = '-'                                    # 'clear' | 'previous' | '-'


def purge_store(tenant, *, user, dry_run=True):
    """Offboard one store's themes (see the module docstring). Returns the PurgePlan; nothing changes when dry_run."""
    schema = tenant.schema_name
    _require_platform_operator(user, 'purge_store', schema=schema)
    from django_tenants.utils import get_public_schema_name
    if schema == get_public_schema_name():
        audit('purge_store', user=user, result='denied', schema=schema)
        raise NotAllowed('The public schema has no store themes to purge.')
    versions = list(ThemeVersion.objects.for_store(tenant).select_related('theme').order_by('theme__name', 'pk'))
    jobs = list(ThemeUploadJob.objects.for_store(tenant).order_by('created_at'))
    quarantine = get_quarantine()
    keys = sorted(set(quarantine.keys_for_tenant(tenant.pk)) | {j.quarantine_key for j in jobs if j.quarantine_key})
    plan = PurgePlan(schema=schema, versions=[(v.theme.name, v.version) for v in versions],
                     jobs=[str(j.pk) for j in jobs], quarantine_keys=keys)
    owned_ids = {v.pk for v in versions}
    pin = TenantThemePin.objects.filter(tenant=tenant).first()
    if pin is not None:
        plan.pin = 'clear' if pin.version_id in owned_ids else 'previous' if pin.previous_version_id in owned_ids \
            else '-'
    if dry_run:
        audit('purge_store', user=user, result='dry_run', schema=schema)
        return plan

    foreign = TenantThemePin.objects.exclude(tenant=tenant).filter(version_id__in=owned_ids).exists() or \
        TenantThemePin.objects.exclude(tenant=tenant).filter(previous_version_id__in=owned_ids).exists()
    if foreign:  # impossible by construction (a store theme is pinnable by its owner only): stop, change nothing
        audit('purge_store', user=user, result='conflict', schema=schema)
        raise NotAllowed('Another store is pinned to one of these versions; nothing was purged.')

    # 1. unpin, revoke (rows), in one transaction so a store never points at a version being removed.
    with transaction.atomic():
        current = TenantThemePin.objects.select_for_update().filter(tenant=tenant).first()
        if current is not None and current.version_id in owned_ids:
            current.delete()
        elif current is not None and current.previous_version_id in owned_ids:
            current.previous_version = None
            current.save(update_fields=['previous_version'])
        ThemeVersion.objects.for_store(tenant).filter(pk__in=owned_ids).update(status=ThemeVersion.STATUS_REVOKED)
    if plan.pin != '-':
        audit('purge_unpin', user=user, schema=schema, reason=plan.pin)
    # 2. files, through the storage APIs (each step audited; a failure stops before any row is deleted).
    store = get_store()
    for version in versions:
        services.unpublish_assets(version, user=user, reason='purge')
        store.delete(version.theme.name, version.version)
        _drop_local_cache(version)
        audit('purge_version', theme=version.theme.name, version=version.version, user=user, schema=schema,
              target_id=version.pk)
    for key in keys:
        if key.rsplit('/', 1)[-1].startswith('.tmp-'):
            quarantine.delete_temp(key)
        else:
            quarantine.delete(key)
    for job in jobs:
        audit('purge_job', user=user, schema=schema, target_id=job.pk)
    # 3. rows: jobs, allowances, versions, themes (PROTECT order).
    with transaction.atomic():
        ThemeUploadJob.objects.for_store(tenant).delete()
        themes = Theme.objects.for_store(tenant)
        TenantThemeAllowance.objects.filter(theme__in=themes).delete()
        ThemeVersion.objects.for_store(tenant).filter(pk__in=owned_ids).delete()
        themes.delete()
    compiled_cache.clear()
    audit('purge_store', user=user, schema=schema, result=f'ok:versions={len(versions)},jobs={len(jobs)}')
    return plan
