"""Every write to the theme registry goes through here. Views and commands stay thin.

Authorisation is checked here as well as in views (deny by default):
- platform functions (install, approve, revoke, allow, disallow) need an active superuser **on the public schema**,
  so a store's own superuser can never act on the platform registry;
- tenant functions (pin, rollback, preview) need active staff of the current store, and only ever touch the
  current store's pin.
Every call, allowed or denied, writes an audit event.
"""
import logging

from django.conf import settings
from django.core.exceptions import ImproperlyConfigured, PermissionDenied
from django.db import connection, transaction
from django.http import Http404
from django.utils import timezone
from django.utils.http import urlencode
from django_tenants.utils import get_public_schema_name, get_tenant_model

from apps.themes.assets import get_asset_target
from apps.themes.audit import audit
from apps.themes.cache import get_cache
from apps.themes.errors import (ManifestInvalid, NotAllowed, PackageInvalid, PinConflict, SignatureInvalid,
                                 ThemeError, ThemeUnavailable, VersionExists)
from apps.themes.manifest import check_name_version, check_platform
from apps.themes.models import TenantThemeAllowance, TenantThemePin, Theme, ThemeVersion
from apps.themes.package import digest, read_package, sha256
from apps.themes.signing import key_tier, verify
from apps.themes.store import get_store

logger = logging.getLogger(__name__)

PREVIEW_SESSION_KEY = 'theme_preview'


def _is_public():
    return connection.schema_name == get_public_schema_name()


def _require_superuser(user, action, theme='-', version='-'):
    if not (_is_public() and user is not None and user.is_authenticated and user.is_active and user.is_superuser):
        audit(action, theme=theme, version=version, user=user, result='denied')
        raise PermissionDenied


def _require_staff(user, action, theme='-', version='-'):
    if _is_public() or user is None or not (user.is_authenticated and user.is_active and user.is_staff):
        audit(action, theme=theme, version=version, user=user, result='denied')
        raise PermissionDenied


def _current_tenant():
    return connection.tenant


# --- platform admin -------------------------------------------------------------------------------------------

def install(name, version, *, user):
    """Fetch a published version from the theme store, verify it and register it as `installed`."""
    _require_superuser(user, 'install', name, version)
    try:
        theme_version = _install(name, version, user)
    except ThemeError:
        audit('install', theme=name, version=version, user=user, result='error')
        raise
    audit('install', theme=name, version=version, user=user)
    return theme_version


def _install(name, version, user):
    check_name_version(name, version)
    if ThemeVersion.objects.filter(theme__name=name, version=version).exists():
        raise VersionExists(f'{name}@{version} is already installed.')
    package, signature = get_store().get(name, version)
    # The signature is checked before the untrusted archive is opened at all.
    key_id = verify(signature, digest(package), expected_tier=None)
    manifest, _ = read_package(package)
    if manifest.tier == Theme.TIER_STORE:
        raise NotAllowed('Store themes are installed only through the upload pipeline.')
    if manifest.tier != key_tier(key_id):
        raise SignatureInvalid(f'Signing key {key_id!r} may not sign {manifest.tier} themes.')
    if (manifest.name, manifest.version) != (name, version):
        raise ManifestInvalid('The package theme.json does not match the requested name and version.')
    check_platform(manifest)

    with transaction.atomic():
        theme, created = Theme.objects.select_for_update().get_or_create(
            name=name, defaults={'display_name': manifest.display_name, 'tier': manifest.tier})
        if theme.tier != manifest.tier:
            raise ManifestInvalid(f'{name} is a {theme.tier} theme; this version says {manifest.tier}.')
        if not created and theme.display_name != manifest.display_name:
            theme.display_name = manifest.display_name
            theme.save(update_fields=['display_name'])
        theme_version = ThemeVersion.objects.create(
            theme=theme, version=version, manifest=manifest.as_dict(), sha256=sha256(package), key_id=key_id,
            installed_by_id=user.pk)
        publish_assets(theme_version)  # fails the install, and rolls it back, if unusable
    return theme_version


def publish_assets(theme_version):
    """Unpack a registered version into the local cache (verifying it) and publish its static files. Used by the
    platform install and, for store-tier versions, only once the platform has approved them (approve_store, pin).
    A store-tier version is never published unless approved, and never with an SVG file (they can carry script)."""
    folder = get_cache().ensure(theme_version)
    if theme_version.theme.tier == Theme.TIER_STORE:
        if not theme_version.is_approved:
            raise NotAllowed('Store theme assets are published only once the platform has approved the version.')
        if any(path.suffix.lower() == '.svg' for path in (folder / 'static').rglob('*')):
            raise PackageInvalid('Store themes may not contain SVG files.')
    get_asset_target().publish(theme_version.theme.name, theme_version.version, folder / 'static')
    return folder


def unpublish_assets(theme_version, *, user=None, reason='-'):
    """Remove a version's published static files (revoke, reject, takedown, purge). Raises ThemeUnavailable if the
    asset target can't be reached; audited either way (names and versions only)."""
    name, version = theme_version.theme.name, theme_version.version
    try:
        get_asset_target().unpublish(name, version)
    except ThemeError:
        audit('unpublish_assets', theme=name, version=version, user=user, result='error', reason=reason)
        raise
    audit('unpublish_assets', theme=name, version=version, user=user, reason=reason)


def approve(theme_version, *, user):
    _require_superuser(user, 'approve', theme_version.theme.name, theme_version.version)
    if theme_version.theme.tier == Theme.TIER_STORE:  # store versions have their own review path (store_services)
        audit('approve', theme=theme_version.theme.name, version=theme_version.version, user=user, result='denied')
        raise NotAllowed('Store themes are approved only through the store review.')
    theme_version.status = ThemeVersion.STATUS_APPROVED
    theme_version.approved_at = timezone.now()
    theme_version.save(update_fields=['status', 'approved_at'])
    audit('approve', theme=theme_version.theme.name, version=theme_version.version, user=user)
    return theme_version


def revoke(theme_version, *, user):
    """Stop a version from being chosen. Refused while any store is pinned to it: move those stores first."""
    name, version = theme_version.theme.name, theme_version.version
    _require_superuser(user, 'revoke', name, version)
    with transaction.atomic():
        pinned = TenantThemePin.objects.select_for_update().filter(version=theme_version).count()
        if pinned:
            audit('revoke', theme=name, version=version, user=user, result='conflict')
            raise PinConflict(f'{pinned} store(s) are pinned to {name}@{version}. Move them to another version first.')
        theme_version.status = ThemeVersion.STATUS_REVOKED
        theme_version.save(update_fields=['status'])
    audit('revoke', theme=name, version=version, user=user)
    if theme_version.theme.tier == Theme.TIER_STORE:
        try:
            unpublish_assets(theme_version, user=user, reason='revoked')  # a revoked store version serves nothing
        except ThemeError:  # audited; the revoke itself stands (rerun `theme takedown` to retry the removal)
            logger.warning('Could not remove the assets of revoked store theme version %s.', theme_version.pk)
    return theme_version


def _require_store_owner(tenant, theme, action, user):
    """A store-tier theme may be allowed for, or pinned to, only the store that owns it."""
    if theme.tier == Theme.TIER_STORE and theme.owner_tenant_id != tenant.pk:
        audit(action, theme=theme.name, user=user, schema=tenant.schema_name, result='denied')
        raise NotAllowed('A store theme is available only to the store that owns it.')


def allow(tenant, theme, *, user):
    _require_superuser(user, 'allow', theme.name)
    _require_store_owner(tenant, theme, 'allow', user)
    TenantThemeAllowance.objects.get_or_create(tenant=tenant, theme=theme)
    audit('allow', theme=theme.name, user=user, schema=tenant.schema_name)


def disallow(tenant, theme, *, user):
    _require_superuser(user, 'disallow', theme.name)
    with transaction.atomic():
        if TenantThemePin.objects.select_for_update().filter(tenant=tenant, version__theme=theme).exists():
            audit('disallow', theme=theme.name, user=user, schema=tenant.schema_name, result='conflict')
            raise PinConflict('The store is pinned to this theme. Move it to another theme first.')
        TenantThemeAllowance.objects.filter(tenant=tenant, theme=theme).delete()
    audit('disallow', theme=theme.name, user=user, schema=tenant.schema_name)


# --- store (tenant) admin -------------------------------------------------------------------------------------

def choosable_versions(tenant):
    """Approved versions of the themes a store may use, newest first within each theme."""
    return (ThemeVersion.objects.filter(status=ThemeVersion.STATUS_APPROVED,
                                        theme__allowances__tenant=tenant)
            .select_related('theme').order_by('theme__name', '-installed_at'))


def _require_choosable(tenant, theme_version, action, user):
    allowed = TenantThemeAllowance.objects.filter(tenant=tenant, theme_id=theme_version.theme_id).exists()
    if not (theme_version.is_approved and allowed):
        audit(action, theme=theme_version.theme.name, version=theme_version.version, user=user, result='denied')
        raise NotAllowed('This theme version is not available to this store.')


def current_pin(tenant):
    return TenantThemePin.objects.select_related('version__theme', 'previous_version__theme').filter(
        tenant=tenant).first()


def _require_store_tier_publish(tenant, theme_versions, action, user):
    """Pin and rollback of a store-tier version also need PERM_PUBLISH, the custom-themes feature and ownership.
    Platform and partner versions keep the plain staff rule."""
    store_versions = [v for v in theme_versions if v is not None and v.theme.tier == Theme.TIER_STORE]
    if not store_versions:
        return
    from apps.dashboard.store_themes.constants import PERM_PUBLISH
    from apps.themes.store_services import _require_store_perm
    first = store_versions[0]
    _require_store_perm(user, PERM_PUBLISH, action, theme=first.theme.name, version=first.version)
    for theme_version in store_versions:
        _require_store_owner(tenant, theme_version.theme, action, user)


def _ensure_available(theme_version, action, user):
    try:
        if theme_version.theme.tier == Theme.TIER_STORE and theme_version.is_approved:
            publish_assets(theme_version)  # idempotent; repairs an approval whose on-commit publish failed
        else:
            get_cache().ensure(theme_version)
    except ThemeUnavailable:
        audit(action, theme=theme_version.theme.name, version=theme_version.version, user=user, result='error')
        raise


def pin(theme_version, *, user, lock_version):
    """Point the current store at an exact version. `lock_version` is the pin's version the page last saw (None
    when the store had no pin); a mismatch means someone else changed it meanwhile."""
    name, version = theme_version.theme.name, theme_version.version
    _require_staff(user, 'pin', name, version)
    tenant = _current_tenant()
    _require_store_tier_publish(tenant, [theme_version], 'pin', user)
    _require_choosable(tenant, theme_version, 'pin', user)
    _ensure_available(theme_version, 'pin', user)  # never pin a version this instance cannot serve
    with transaction.atomic():
        current = TenantThemePin.objects.select_for_update().filter(tenant=tenant).first()
        if current is None:
            if lock_version not in (None, 0):
                raise PinConflict('The theme was changed by someone else. Reload to see it.')
            current = TenantThemePin.objects.create(tenant=tenant, version=theme_version, changed_by_id=user.pk)
        else:
            if lock_version != current.lock_version:
                raise PinConflict('The theme was changed by someone else. Reload to see it.')
            if current.version_id != theme_version.pk:
                current.previous_version_id = current.version_id
                current.version = theme_version
            current.changed_by_id = user.pk
            current.lock_version += 1
            current.save()
    audit('pin', theme=name, version=version, user=user)
    return current


def rollback(*, user, lock_version):
    """Swap the current store's pin with the version before it."""
    _require_staff(user, 'rollback')
    tenant = _current_tenant()
    with transaction.atomic():
        current = TenantThemePin.objects.select_for_update().filter(tenant=tenant).first()
        if current is None or current.previous_version_id is None:
            audit('rollback', user=user, result='denied')
            raise NotAllowed('There is no earlier theme version to go back to.')
        previous = ThemeVersion.objects.select_related('theme').get(pk=current.previous_version_id)
        live = ThemeVersion.objects.select_related('theme').get(pk=current.version_id)
        _require_store_tier_publish(tenant, [previous, live], 'rollback', user)
        if lock_version != current.lock_version:
            raise PinConflict('The theme was changed by someone else. Reload to see it.')
        _require_choosable(tenant, previous, 'rollback', user)
        _ensure_available(previous, 'rollback', user)
        current.previous_version_id, current.version = current.version_id, previous
        current.changed_by_id = user.pk
        current.lock_version += 1
        current.save()
    audit('rollback', theme=previous.theme.name, version=previous.version, user=user)
    return current


def start_preview(request, theme_version):
    """Show a version to this staff user only (stored in their session) until they exit preview. The resolver checks
    the same rules again on every request.

    Platform and partner versions: approved and allowed for the store. Store-tier versions: the store guard (upload or
    publish permission, custom-themes feature), found through for_store(tenant) (another store's version is a 404),
    in `installed`, `submitted` or `approved`, and only by the version's uploader or a publish-permission holder."""
    name, version = theme_version.theme.name, theme_version.version
    user = request.user
    _require_staff(user, 'preview_start', name, version)
    tenant = _current_tenant()
    if theme_version.theme.tier == Theme.TIER_STORE:
        theme_version = _require_store_previewable(tenant, theme_version, user)
    else:
        _require_choosable(tenant, theme_version, 'preview_start', user)
    _ensure_available(theme_version, 'preview_start', user)
    request.session[PREVIEW_SESSION_KEY] = theme_version.pk
    audit('preview_start', theme=name, version=version, user=request.user)


def _require_store_previewable(tenant, theme_version, user):
    from apps.dashboard.store_themes.constants import PERM_PUBLISH, PERM_UPLOAD
    from apps.themes.resolver import PREVIEWABLE_STORE_STATUSES
    from apps.themes.store_services import _require_any_store_perm
    pk = theme_version.pk
    _require_any_store_perm(user, (PERM_UPLOAD, PERM_PUBLISH), 'preview_start', target_id=pk)
    owned = ThemeVersion.objects.for_store(tenant).select_related('theme').filter(pk=pk).first()
    if owned is None:
        audit('preview_start', user=user, result='denied', target_id=pk)
        raise Http404
    if owned.status not in PREVIEWABLE_STORE_STATUSES:
        audit('preview_start', theme=owned.theme.name, version=owned.version, user=user, result='denied',
              target_id=pk)
        raise NotAllowed('This theme version cannot be previewed.')
    from apps.themes.resolver import may_preview_store_version
    if not may_preview_store_version(user, tenant, owned):
        # Another staff member's version: only its uploader or a publisher may preview it.
        audit('preview_start', theme=owned.theme.name, version=owned.version, user=user, result='denied',
              target_id=pk)
        raise PermissionDenied
    return owned


def end_preview(request):
    if request.session.pop(PREVIEW_SESSION_KEY, None) is not None:
        audit('preview_end', user=request.user)


# --- platform review sandbox ----------------------------------------------------------------------------------

def sandbox_preview_url(version, *, user):
    """A 15-minute link that renders a `submitted` or `approved` store version on the review sandbox store
    (settings.THEME_REVIEW_SANDBOX_SCHEMA, synthetic ACME-TEST data only). Platform reviewers only, on the public
    schema. The token is signed with TimestampSigner(salt='themes.review') and carries only the version id; the
    resolver accepts it only on the sandbox schema. Raises ImproperlyConfigured when the sandbox store or its primary
    domain is missing."""
    from apps.themes.resolver import REVIEW_PARAM, REVIEWABLE_STATUSES, sign_review_token
    from apps.themes.store_services import _require_platform_reviewer
    pk = getattr(version, 'pk', None)
    _require_platform_reviewer(user, 'review_sandbox_url', target_id=pk if pk is not None else 'invalid')
    version = ThemeVersion.objects.select_related('theme').filter(pk=pk).first() if pk is not None else None
    if version is None or version.theme.tier != Theme.TIER_STORE or version.status not in REVIEWABLE_STATUSES:
        audit('review_sandbox_url', user=user, result='denied', target_id=pk if pk is not None else 'invalid')
        raise NotAllowed('Only submitted or approved store theme versions can be opened in the review sandbox.')
    schema = settings.THEME_REVIEW_SANDBOX_SCHEMA
    sandbox = get_tenant_model().objects.filter(schema_name=schema).first() if schema else None
    domain = sandbox.get_primary_domain() if sandbox is not None and schema != get_public_schema_name() else None
    if domain is None:
        audit('review_sandbox_url', theme=version.theme.name, version=version.version, user=user, result='error',
              target_id=pk)
        raise ImproperlyConfigured(
            'THEME_REVIEW_SANDBOX_SCHEMA must name an existing sandbox store (not the public schema) that has a '
            'primary domain. Create it with seed_sandbox and give it a primary domain.')
    url = f'https://{domain.domain}/?{urlencode({REVIEW_PARAM: sign_review_token(version.pk)})}'
    audit('review_sandbox_url', theme=version.theme.name, version=version.version, user=user, target_id=pk)
    return url


# --- operations (management commands, platform admin) ----------------------------------------------------------

def admin_pin(tenant, theme_version, *, user):
    """A platform admin points a store at an approved version (allowing the theme for it). Used by migrate-legacy,
    the dev loop and the platform admin screens."""
    name, version = theme_version.theme.name, theme_version.version
    _require_superuser(user, 'admin_pin', name, version)
    if not theme_version.is_approved:
        raise NotAllowed('Only approved versions can be pinned.')
    _require_store_owner(tenant, theme_version.theme, 'admin_pin', user)
    get_cache().ensure(theme_version)
    with transaction.atomic():
        TenantThemeAllowance.objects.get_or_create(tenant=tenant, theme=theme_version.theme)
        current = TenantThemePin.objects.select_for_update().filter(tenant=tenant).first()
        if current is None:
            current = TenantThemePin.objects.create(tenant=tenant, version=theme_version, changed_by_id=user.pk)
        elif current.version_id != theme_version.pk:
            current.previous_version_id = current.version_id
            current.version = theme_version
            current.changed_by_id = user.pk
            current.lock_version += 1
            current.save()
    audit('admin_pin', theme=name, version=version, user=user, schema=tenant.schema_name)
    return current


REPIN_MOVED, REPIN_CLEARED, REPIN_NOOP = 'moved', 'cleared', 'noop'
REASON_FEATURE_LOST = 'feature_lost'


def system_repin(tenant, theme_version, *, reason=REASON_FEATURE_LOST):
    """System-level move of a store off a store-tier theme because its subscription lost the custom-themes feature: to
    `theme_version`, or, when None, clear the pin so the storefront falls back to the platform templates. No acting user
    (changed_by_id and the audit user_id are None). Runs only on the public schema (never inside a request).

    Only ever moves AWAY from a store-tier version. A non-None target must be non-store tier, approved and allowed for
    this store, else NotAllowed (audited as denied). Under the pin lock the feature is checked again: if the store has
    it back, nothing changes. A pin that is not on a store-tier version is left alone. Versions, files and allowances
    are never touched. Returns REPIN_MOVED, REPIN_CLEARED or REPIN_NOOP."""
    if reason != REASON_FEATURE_LOST:
        raise ValueError('Unknown re-pin reason.')
    schema = tenant.schema_name
    if not _is_public():
        audit('entitlement_unpin', user=None, result='denied', schema=schema, reason=reason)
        raise NotAllowed('A system re-pin only runs on the public schema.')
    if theme_version is not None:
        allowed = TenantThemeAllowance.objects.filter(tenant=tenant, theme_id=theme_version.theme_id).exists()
        if theme_version.theme.tier == Theme.TIER_STORE or not theme_version.is_approved or not allowed:
            audit('entitlement_unpin', theme=theme_version.theme.name, version=theme_version.version, user=None,
                  result='denied', schema=schema, reason=reason)
            raise NotAllowed('A system re-pin only targets an approved, allowed, non-store version.')
    from apps.dashboard.store_themes.constants import FEATURE
    from apps.subscriptions import resolver
    with transaction.atomic():
        current = TenantThemePin.objects.select_for_update().select_related('version__theme').filter(
            tenant=tenant).first()
        if current is None or current.version.theme.tier != Theme.TIER_STORE:
            return REPIN_NOOP
        if resolver.has_feature(tenant, FEATURE):  # regained since the caller looked
            return REPIN_NOOP
        old_name, old_version = current.version.theme.name, current.version.version
        if theme_version is None:
            current.delete()
            outcome = REPIN_CLEARED
        else:
            current.previous_version_id = current.version_id
            current.version = theme_version
            current.changed_by_id = None
            current.lock_version += 1
            current.save()
            outcome = REPIN_MOVED
    audit('entitlement_unpin', theme=old_name, version=old_version, user=None, schema=schema, reason=reason,
          to_theme=theme_version.theme.name if theme_version else '-',
          to_version=theme_version.version if theme_version else '-')
    return outcome


def migrate_legacy(*, user):
    """Give every store that still relies on Tenant.template_dir_name an allowance and an exact pin to the newest
    approved version of that theme. Idempotent. Returns counts only: (pinned, already_pinned, no_version)."""
    from multitenancy.models import Tenant
    from apps.themes.resolver import newest_approved
    _require_superuser(user, 'migrate_legacy')
    pinned = already = missing = 0
    tenants = Tenant.objects.exclude(schema_name=get_public_schema_name()).exclude(
        template_dir_name__isnull=True).exclude(template_dir_name='')
    for tenant in tenants:
        if TenantThemePin.objects.filter(tenant=tenant).exists():
            already += 1
            continue
        version = newest_approved(tenant.template_dir_name)
        if version is None:
            missing += 1
            continue
        admin_pin(tenant, version, user=user)
        pinned += 1
    audit('migrate_legacy', user=user, result=f'ok:pinned={pinned},already={already},missing={missing}')
    return pinned, already, missing


def system_actor():
    """The actor for management commands, which only operators with shell access can run. Audit lines show
    user_id=None for these."""
    from types import SimpleNamespace
    return SimpleNamespace(pk=None, is_authenticated=True, is_active=True, is_superuser=True, is_staff=True)
