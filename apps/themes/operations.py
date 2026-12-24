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
are never touched. It is refused while the store's custom-themes feature is on (unless forced), holds the store's tenant
row lock for its database step, and removes files only after that step commits (see purge_store).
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


def _purge_plan(tenant, schema):
    versions = list(ThemeVersion.objects.for_store(tenant).select_related('theme').order_by('theme__name', 'pk'))
    jobs = list(ThemeUploadJob.objects.for_store(tenant).order_by('created_at'))
    keys = sorted(set(get_quarantine().keys_for_tenant(tenant.pk))
                  | {j.quarantine_key for j in jobs if j.quarantine_key})
    plan = PurgePlan(schema=schema, versions=[(v.theme.name, v.version) for v in versions],
                     jobs=[str(j.pk) for j in jobs], quarantine_keys=keys)
    owned_ids = {v.pk for v in versions}
    pin = TenantThemePin.objects.filter(tenant=tenant).first()
    if pin is not None:
        plan.pin = 'clear' if pin.version_id in owned_ids else 'previous' if pin.previous_version_id in owned_ids \
            else '-'
    return plan, versions, jobs, owned_ids


def purge_store(tenant, *, user, dry_run=True, force_feature_on=False):
    """Offboard one store's themes (see the module docstring). Returns the PurgePlan; nothing changes when dry_run.

    Refused while the store's `themes.custom_themes` feature is on, unless force_feature_on. The whole purge holds the
    store's Tenant row lock (select_for_update), the lock store_services._commit takes, so an upload commit runs
    before or after it, never in between (one that waited finds its job gone and stops). Rows go first, in that
    transaction; files (published assets, packages, cache folders, quarantined uploads) are removed only after it
    commits (transaction.on_commit), so a purge that fails leaves every row and every file in place."""
    from apps.dashboard.store_themes.constants import FEATURE
    from apps.subscriptions.resolver import has_feature
    from multitenancy.models import Tenant
    schema = tenant.schema_name
    _require_platform_operator(user, 'purge_store', schema=schema)
    from django_tenants.utils import get_public_schema_name
    if schema == get_public_schema_name():
        audit('purge_store', user=user, result='denied', schema=schema)
        raise NotAllowed('The public schema has no store themes to purge.')
    if dry_run:
        plan = _purge_plan(tenant, schema)[0]
        audit('purge_store', user=user, result='dry_run', schema=schema)
        return plan

    files = []
    try:
        with transaction.atomic():
            Tenant.objects.select_for_update().get(pk=tenant.pk)  # same lock as store_services._commit
            if has_feature(tenant, FEATURE) and not force_feature_on:
                audit('purge_store', user=user, result='feature_on', schema=schema)
                raise NotAllowed('Custom themes are still on for this store: turn the feature off first (or pass '
                                 '--force-feature-on).')
            plan, versions, jobs, owned_ids = _purge_plan(tenant, schema)
            foreign = TenantThemePin.objects.exclude(tenant=tenant).filter(
                Q(version_id__in=owned_ids) | Q(previous_version_id__in=owned_ids)).exists()
            if foreign:  # impossible by construction (a store theme is pinnable by its owner only): change nothing
                audit('purge_store', user=user, result='conflict', schema=schema)
                raise NotAllowed('Another store is pinned to one of these versions; nothing was purged.')
            current = TenantThemePin.objects.select_for_update().filter(tenant=tenant).first()
            if current is not None and current.version_id in owned_ids:
                current.delete()
            elif current is not None and current.previous_version_id in owned_ids:
                current.previous_version = None
                current.save(update_fields=['previous_version'])
            ThemeUploadJob.objects.for_store(tenant).delete()
            themes = Theme.objects.for_store(tenant)
            TenantThemeAllowance.objects.filter(theme__in=themes).delete()
            ThemeVersion.objects.for_store(tenant).filter(pk__in=owned_ids).delete()
            themes.delete()
            files = [(v.pk, v.theme.name, v.version, v) for v in versions]

            def remove_files():
                _purge_files(plan, files, jobs, user=user, schema=schema, forced=force_feature_on)
            transaction.on_commit(remove_files)
    except NotAllowed:
        raise
    except Exception:
        audit('purge_store', user=user, result='error', schema=schema)
        raise
    return plan


def _purge_files(plan, files, jobs, *, user, schema, forced):
    """After the purge's rows are gone: published assets, packages, local cache folders and quarantined uploads, each
    audited. A storage error is logged and audited (result=error) and the rest still runs; re-run purge_store's file
    step by hand from the audit trail if one fails (the rows can't come back)."""
    if plan.pin != '-':
        audit('purge_unpin', user=user, schema=schema, reason=plan.pin)
    store = get_store()
    failures = 0
    for version_id, name, number, version in files:
        try:
            services.unpublish_assets(version, user=user, reason='purge')
            store.delete(name, number)
            _drop_local_cache(version)
            result = 'ok'
        except Exception as error:  # noqa: BLE001 (storage backends raise many kinds; keep going, record it)
            failures += 1
            result = 'error'
            logger.error('Purge could not remove the files of theme version %s (%s).', version_id,
                         type(error).__name__)
        audit('purge_version', theme=name, version=number, user=user, schema=schema, target_id=version_id,
              result=result)
    quarantine = get_quarantine()
    for key in plan.quarantine_keys:
        try:
            if key.rsplit('/', 1)[-1].startswith('.tmp-'):
                quarantine.delete_temp(key)
            else:
                quarantine.delete(key)
        except Exception as error:  # noqa: BLE001
            failures += 1
            logger.error('Purge could not remove a quarantined upload (%s).', type(error).__name__)
    for job in jobs:
        audit('purge_job', user=user, schema=schema, target_id=job.pk)
    compiled_cache.clear()
    audit('purge_store', user=user, schema=schema,
          result=f'{"ok" if not failures else "files_failed"}:versions={len(files)},jobs={len(jobs)}'
                 + (',forced' if forced else ''))
