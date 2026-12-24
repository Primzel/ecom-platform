"""Which theme version the current request renders with.

Order: the platform reviewer sandbox (only on settings.THEME_REVIEW_SANDBOX_SCHEMA), a staff user's preview (their
session), then the store's pin, then, during the transition only, the legacy `Tenant.template_dir_name` (newest
approved version of a theme with that name), then none (platform templates only).

The pin is read from the database once per request (one indexed query), not cached: this deployment has no shared
cache, and a per-process cache would let some workers serve an old theme after a change. Every worker and instance
sees a pin change on its next request. A shopper request makes no other query: the preview and sandbox branches only
query when a session key or the review token is present.

Previews (AC-3, AC-4) are re-authorised on every request, never only when they start:
- store-tier versions only through `ThemeVersion.objects.for_store(connection.tenant)`, in `installed`, `submitted` or
  `approved`, for active staff holding the upload or publish permission while the store has the custom-themes feature;
- platform and partner versions: approved and allowed for the store (unchanged).
A preview that fails a check is dropped from the session and audited as `preview_denied`.

The reviewer sandbox (SC-7) is the one place a store theme renders outside its owning store: a platform reviewer opens
a 15-minute signed link (services.sandbox_preview_url) on the dedicated sandbox store, which holds synthetic ACME-TEST
data only. The link is accepted only on that schema, only for `submitted`/`approved` store versions, and is swapped
into the sandbox session with its absolute expiry so navigation inside the sandbox keeps working.

ActiveThemeMiddleware resolves once per request and stores the result in a context variable, which the template
loader and {% theme_static %} read. Outside a request (emails from Celery, management commands) the store's pin is
used, never a preview. The middleware also sets on the request, for the CSP (apps.dashboard.integrations):
- `theme_preview_runs_js`: True only for the uploader previewing their own store-tier version (preview_runs_js);
- `theme_review_sandbox`: True for a reviewer sandbox render (its JS policy is the CSP's decision; never the above).
"""
import contextvars
import time

from django.conf import settings
from django.core import signing
from django.db import connection
from django_tenants.utils import get_public_schema_name

from apps.themes.audit import audit
from apps.themes.manifest import semver_key
from apps.themes.models import Theme, ThemeVersion

_UNSET = object()

_active = contextvars.ContextVar('active_theme', default=_UNSET)
# Per-request map of a theme version id that could not be served to the version served instead (None: platform
# templates). Set to a fresh dict by the middleware; None outside a request. Filled only by the loader's fallback.
_fallbacks = contextvars.ContextVar('theme_fallbacks', default=None)

PREVIEWABLE_STORE_STATUSES = (ThemeVersion.STATUS_INSTALLED, ThemeVersion.STATUS_SUBMITTED,
                              ThemeVersion.STATUS_APPROVED)
REVIEWABLE_STATUSES = (ThemeVersion.STATUS_SUBMITTED, ThemeVersion.STATUS_APPROVED)
REVIEW_PARAM = 'theme_review'
REVIEW_SESSION_KEY = 'theme_review_sandbox'
REVIEW_SALT = 'themes.review'
REVIEW_MAX_AGE = 15 * 60
_MAX_TOKEN_CHARS = 256


def _lookup_pinned(tenant):
    from apps.themes.models import TenantThemePin
    pin = TenantThemePin.objects.select_related('version__theme').filter(tenant=tenant).first()
    if pin is not None:
        return pin.version
    legacy_name = getattr(tenant, 'template_dir_name', None)
    return newest_approved(legacy_name) if legacy_name else None


def newest_approved(theme_name):
    """The newest approved platform or partner version of a theme by semantic version, or None."""
    versions = ThemeVersion.objects.select_related('theme').filter(
        theme__name=theme_name, status=ThemeVersion.STATUS_APPROVED,
        theme__tier__in=(Theme.TIER_PLATFORM, Theme.TIER_PARTNER))  # a store theme is never a legacy match
    return max(versions, key=lambda v: semver_key(v.version), default=None)


def pinned_theme(tenant=None):
    """The store's pinned (or legacy) theme version. None on the public schema or without a theme."""
    tenant = tenant or getattr(connection, 'tenant', None)
    if tenant is None or tenant.schema_name == get_public_schema_name():
        return None
    return _lookup_pinned(tenant)


def _int_id(value):
    return value if isinstance(value, int) and not isinstance(value, bool) and value > 0 else None


# --- staff preview ----------------------------------------------------------------------------------------------

def may_preview_store_tier(user, tenant):
    """Active staff of this store holding the upload or publish permission, and the store has custom themes."""
    from apps.dashboard.store_themes.constants import PERM_PUBLISH, PERM_UPLOAD
    from apps.themes.store_services import has_store_perm
    return has_store_perm(user, (PERM_UPLOAD, PERM_PUBLISH), tenant)


def _preview_theme(request, tenant):
    from apps.themes.models import TenantThemeAllowance
    from apps.themes.services import PREVIEW_SESSION_KEY
    session = getattr(request, 'session', None)
    user = getattr(request, 'user', None)
    if session is None or user is None:
        return None
    raw = session.get(PREVIEW_SESSION_KEY)
    if raw is None or not (user.is_authenticated and user.is_active and user.is_staff):
        return None
    pk, reason = _int_id(raw), None
    if pk is None:
        reason = 'invalid'
    else:
        # Store-tier versions are only ever read through for_store(tenant): another store's id is simply not found.
        version = ThemeVersion.objects.for_store(tenant).select_related('theme').filter(pk=pk).first()
        if version is not None:
            if version.status not in PREVIEWABLE_STORE_STATUSES:
                reason = 'status'
            elif not may_preview_store_tier(user, tenant):
                reason = 'permission'
            else:
                return version
        else:
            version = ThemeVersion.objects.select_related('theme').filter(
                pk=pk, status=ThemeVersion.STATUS_APPROVED,
                theme__tier__in=(Theme.TIER_PLATFORM, Theme.TIER_PARTNER)).first()
            if version is not None and TenantThemeAllowance.objects.filter(
                    tenant=tenant, theme_id=version.theme_id).exists():
                return version
            reason = 'not_allowed'
    session.pop(PREVIEW_SESSION_KEY, None)
    audit('preview_denied', user=user, result='denied', target_id=pk if pk is not None else 'invalid', reason=reason)
    return None


def preview_runs_js(request, version):
    """True only when `version` is a store-tier version of this store and the request's user uploaded it: the uploader
    previewing their own code. Never for platform or partner versions, other staff, shoppers or sandbox renders."""
    user = getattr(request, 'user', None)
    tenant = getattr(connection, 'tenant', None)
    if version is None or user is None or tenant is None or not getattr(user, 'is_authenticated', False):
        return False
    return (version.theme.tier == Theme.TIER_STORE and version.theme.owner_tenant_id == tenant.pk
            and version.uploaded_by_id is not None and version.uploaded_by_id == user.pk)


# --- reviewer sandbox -------------------------------------------------------------------------------------------

def sign_review_token(version_pk):
    """A token carrying only the version id, valid for REVIEW_MAX_AGE seconds."""
    return signing.TimestampSigner(salt=REVIEW_SALT).sign_object({'v': version_pk})


def _unsign_review_token(token):
    """(version id, absolute expiry in epoch seconds) for a valid, unexpired token, else None."""
    if not isinstance(token, str) or not token or len(token) > _MAX_TOKEN_CHARS:
        return None
    signer = signing.TimestampSigner(salt=REVIEW_SALT)
    try:
        data = signer.unsign_object(token, max_age=REVIEW_MAX_AGE)
        signed_at = signing.b62_decode(token.rsplit(signer.sep, 2)[-2])  # authentic: the signature covers it
    except Exception:  # any malformed, tampered or expired token is refused, never a 500
        return None
    if not isinstance(data, dict) or set(data) != {'v'} or _int_id(data['v']) is None:
        return None
    return data['v'], signed_at + REVIEW_MAX_AGE


def _reviewable(pk):
    # Deliberately not for_store: the sandbox renders another store's theme. Gated by the signed token and schema.
    return ThemeVersion.objects.select_related('theme').filter(
        pk=pk, theme__tier=Theme.TIER_STORE, status__in=REVIEWABLE_STATUSES).first()


def _sandbox_denied(session, reason, target_id=None):
    if session is not None:
        session.pop(REVIEW_SESSION_KEY, None)
    audit('review_sandbox_denied', result='denied', reason=reason, target_id=target_id)


def _review_sandbox_theme(request):
    session = getattr(request, 'session', None)
    query = getattr(request, 'GET', None)
    token = query.get(REVIEW_PARAM) if query is not None else None
    if token:
        claim = _unsign_review_token(token)
        if claim is None:
            _sandbox_denied(session, 'token')
            return None
        pk, expires = claim
        version = _reviewable(pk)
        if version is None:
            _sandbox_denied(session, 'status', pk)
            return None
        if session is not None:
            session[REVIEW_SESSION_KEY] = {'v': pk, 'exp': expires}
        audit('review_sandbox', theme=version.theme.name, version=version.version, target_id=pk)
        return version
    claim = session.get(REVIEW_SESSION_KEY) if session is not None else None
    if claim is None:
        return None
    pk = _int_id(claim.get('v')) if isinstance(claim, dict) else None
    expires = claim.get('exp') if isinstance(claim, dict) else None
    if pk is None or not isinstance(expires, int) or isinstance(expires, bool) or expires <= time.time():
        _sandbox_denied(session, 'expired', pk)
        return None
    version = _reviewable(pk)
    if version is None:
        _sandbox_denied(session, 'status', pk)
        return None
    return version


def is_review_sandbox():
    return connection.schema_name == getattr(settings, 'THEME_REVIEW_SANDBOX_SCHEMA', None)


# --- resolution ---------------------------------------------------------------------------------------------------

def _set_flags(request, *, runs_js=False, sandbox=False):
    request.theme_preview_runs_js = runs_js
    request.theme_review_sandbox = sandbox


def resolve(request):
    """The theme version for a request: sandbox review, preview, then pin, then legacy, then None."""
    _set_flags(request)
    tenant = getattr(connection, 'tenant', None)
    if tenant is None or tenant.schema_name == get_public_schema_name():
        return None
    if is_review_sandbox():
        version = _review_sandbox_theme(request)
        if version is not None:
            _set_flags(request, sandbox=True)
            return version
    else:
        query = getattr(request, 'GET', None)
        if query is not None and query.get(REVIEW_PARAM):
            audit('review_sandbox_denied', result='denied', reason='schema')  # never the token itself
    version = _preview_theme(request, tenant)
    if version is not None:
        _set_flags(request, runs_js=preview_runs_js(request, version))
        return version
    return pinned_theme(tenant)


def active_theme():
    """The theme version being rendered: the one the middleware set for this request (or what the loader fell back to
    when it could not be served), else the store's pin."""
    value = _active.get()
    if value is _UNSET:
        return pinned_theme()
    fallbacks = _fallbacks.get()
    if fallbacks and value is not None and value.pk in fallbacks:
        return fallbacks[value.pk]
    return value


def request_fallbacks():
    """This request's fallback map (version id -> served version or None), or None outside a request."""
    return _fallbacks.get()


def is_previewing(request):
    from apps.themes.services import PREVIEW_SESSION_KEY
    session = getattr(request, 'session', None)
    return bool(session and session.get(PREVIEW_SESSION_KEY))


class ActiveThemeMiddleware:
    """Resolve the theme once per request. Must come after the tenant, session and authentication middleware."""

    def __init__(self, get_response):
        self.get_response = get_response

    def __call__(self, request):
        token = _active.set(resolve(request))
        fallbacks_token = _fallbacks.set({})
        try:
            return self.get_response(request)
        finally:
            _fallbacks.reset(fallbacks_token)
            _active.reset(token)
