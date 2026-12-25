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
  `approved`, for active staff holding the upload or publish permission while the store has the custom-themes feature,
  and only for the version's uploader or a holder of the publish permission (may_preview_store_version). Its JS runs
  only for the uploader (preview_runs_js), and never on dashboard or admin pages: resolve() returns the platform
  templates there for any store-tier version;
- platform and partner versions: approved and allowed for the store (unchanged).
A preview that fails a check is dropped from the session and audited as `preview_denied`.

The reviewer sandbox (SC-7) is the one place a store theme renders outside its owning store: a platform reviewer opens
a 15-minute signed link (services.sandbox_preview_url) on the dedicated sandbox store, which holds synthetic ACME-TEST
data only. The link is accepted only on that schema, only for `submitted`/`approved` store versions, and is swapped
into the sandbox session with its absolute expiry so navigation inside the sandbox keeps working.

ActiveThemeMiddleware resolves once per request and stores the result in a context variable, which the template
loader and {% theme_static %} read. Outside a request (emails from Celery, management commands) the store's pin is
used, never a preview.

Request contract (read by the CSP, apps.dashboard.integrations, which runs outside this middleware, after the context
variables are reset; every attribute is always set by the time the response leaves this middleware):
- `theme_preview_runs_js` (bool): True only for the uploader previewing their own store-tier version (preview_runs_js);
- `theme_preview_js_version_id` (int or None): the version id that decision was made for. JS may be allowed only when
  this equals `theme_served_version_id`: if the loader fell back to another version, the binding no longer matches;
- `theme_review_sandbox` (bool): a reviewer sandbox render (its JS policy is the CSP's; never the preview JS rule);
- `theme_sandbox_version_id` (int or None): the version the sandbox claim names (None outside the sandbox);
- `theme_served_asset` (ServedAsset or None): name, version, status and owner of the served version, so the CSP can
  name its published asset prefix without a query;
- `theme_served_version_id` (int or None) and `theme_served_tier` (str or None): the version whose templates the
  loader actually used (after any fallback); None for platform templates. When no template was loaded, the resolved
  version. Recorded by the loader in this request's state, copied onto the request before the state is reset.
Preview and sandbox responses get never-cache headers. A sandbox render whose package cannot be loaded never falls
back: the response is a plain 503.
"""
import contextvars
import logging
import time

from django.conf import settings
from django.core import signing
from django.db import connection
from django.http import HttpResponse
from django.http.response import HttpResponseBase
from django.utils.cache import add_never_cache_headers
from django_tenants.utils import get_public_schema_name

from apps.themes.audit import audit
from apps.themes.errors import ReviewSandboxUnavailable
from apps.themes.manifest import semver_key
from apps.themes.models import Theme, ThemeVersion

logger = logging.getLogger(__name__)

_UNSET = object()


class ServedAsset(tuple):
    """What the CSP needs about the served version, read from objects already loaded (no query): (name, version,
    status, owner tenant id)."""
    __slots__ = ()

    def __new__(cls, name, version, status, owner_id):
        return super().__new__(cls, (name, version, status, owner_id))

    name = property(lambda self: self[0])
    version = property(lambda self: self[1])
    status = property(lambda self: self[2])
    owner_id = property(lambda self: self[3])

_active = contextvars.ContextVar('active_theme', default=_UNSET)
# Per-request state, a fresh dict set by the middleware (None outside a request):
# - fallbacks: theme version id that could not be served -> version served instead (None: platform templates);
# - sandbox: this is a reviewer sandbox render (the loader must not fall back);
# - served: the version whose templates the loader last used (None: platform templates), _UNSET until then;
# - templates: theme templates this request already compiled, by file (see request_templates).
_state = contextvars.ContextVar('theme_request_state', default=None)

PREVIEWABLE_STORE_STATUSES = (ThemeVersion.STATUS_INSTALLED, ThemeVersion.STATUS_SUBMITTED,
                              ThemeVersion.STATUS_APPROVED)
REVIEWABLE_STATUSES = (ThemeVersion.STATUS_SUBMITTED, ThemeVersion.STATUS_APPROVED)
REVIEW_PARAM = 'theme_review'
REVIEW_SESSION_KEY = 'theme_review_sandbox'
REVIEW_SALT = 'themes.review'
REVIEW_MAX_AGE = 15 * 60  # inclusive: valid while now - signed_at <= REVIEW_MAX_AGE (token and session alike)
REVIEW_UNAVAILABLE = 'This theme version could not be loaded for review.'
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


def may_preview_store_version(user, tenant, version):
    """may_preview_store_tier, and the user uploaded this version or holds the publish permission: a plain uploader
    never previews another staff member's unreviewed code (their JS would not run, but their markup would render in
    this staff session)."""
    from apps.dashboard.store_themes.constants import PERM_PUBLISH
    if not may_preview_store_tier(user, tenant):
        return False
    own = version.uploaded_by_id is not None and version.uploaded_by_id == getattr(user, 'pk', None)
    return own or user.has_perm(PERM_PUBLISH)


def _preview_theme(request, tenant):
    from apps.themes.models import TenantThemeAllowance
    from apps.themes.services import PREVIEW_SESSION_KEY
    session = getattr(request, 'session', None)
    user = getattr(request, 'user', None)
    if session is None or user is None:
        return None
    raw = session.get(PREVIEW_SESSION_KEY)
    if raw is None:
        return None
    if not (user.is_authenticated and user.is_active and user.is_staff):
        session.pop(PREVIEW_SESSION_KEY, None)  # stale (logged out, demoted): drop it before any banner logic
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
            elif not may_preview_store_version(user, tenant, version):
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


def _expired(expires):
    return int(time.time()) > expires


def _read_review_token(token):
    """(version id, absolute expiry in epoch seconds) for a correctly signed token (expired or not), else None.
    Only the HMAC is checked here: no query."""
    if not isinstance(token, str) or not token or len(token) > _MAX_TOKEN_CHARS:
        return None
    signer = signing.TimestampSigner(salt=REVIEW_SALT)
    try:
        data = signer.unsign_object(token)  # signature only; the age is checked by the caller (inclusive)
        signed_at = signing.b62_decode(token.rsplit(signer.sep, 2)[-2])  # authentic: the signature covers it
    except Exception:  # any malformed or tampered token is refused, never a 500
        return None
    if not isinstance(data, dict) or set(data) != {'v'} or _int_id(data['v']) is None:
        return None
    return data['v'], signed_at + REVIEW_MAX_AGE


def _unsigned_token_ignored():
    # Unsigned or malformed tokens are noise anyone can send: a debug line only, never the token.
    logger.debug('Ignored a theme review token that is not correctly signed on schema %s.',
                 getattr(connection, 'schema_name', '-'))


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
        claim = _read_review_token(token)
        if claim is None:
            if session is not None:
                session.pop(REVIEW_SESSION_KEY, None)
            _unsigned_token_ignored()
            return None
        pk, expires = claim
        if _expired(expires):
            _sandbox_denied(session, 'expired', pk)
            return None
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
    if pk is None or not isinstance(expires, int) or isinstance(expires, bool) or _expired(expires):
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

def _set_flags(request, *, runs_js=False, js_version_id=None, sandbox=False, sandbox_version_id=None,
               uncacheable=False):
    request.theme_preview_runs_js = runs_js
    request.theme_preview_js_version_id = js_version_id if runs_js else None
    request.theme_review_sandbox = sandbox
    request.theme_sandbox_version_id = sandbox_version_id if sandbox else None
    request._theme_uncacheable = uncacheable


def _on_dashboard(request):
    """Dashboard and admin paths (the CSP's DASHBOARD zone, same function): a store-tier theme never renders there."""
    path = getattr(request, 'path_info', None)
    if not isinstance(path, str):
        return False  # not an HTTP request (tests' stand-ins): the storefront rules apply
    from apps.dashboard.integrations.zones import request_on_dashboard
    return request_on_dashboard(request)


def resolve(request):
    """The theme version for a request: sandbox review, preview, then pin, then legacy, then None.

    A store-tier version (pin, preview or sandbox) is never applied to a dashboard or admin page (AC-6, SC-18): those
    render with the platform templates, and the request contract says so (no JS binding, no sandbox flag). The
    preview stays in the session for the next storefront page."""
    version = _resolve(request)
    if version is not None and version.theme.tier not in (Theme.TIER_PLATFORM, Theme.TIER_PARTNER) \
            and _on_dashboard(request):
        _set_flags(request, uncacheable=getattr(request, '_theme_uncacheable', False))
        return None
    return version


def _resolve(request):
    _set_flags(request)
    tenant = getattr(connection, 'tenant', None)
    if tenant is None or tenant.schema_name == get_public_schema_name():
        return None
    if is_review_sandbox():
        version = _review_sandbox_theme(request)
        if version is not None:
            _set_flags(request, sandbox=True, sandbox_version_id=version.pk, uncacheable=True)
            return version
    else:
        query = getattr(request, 'GET', None)
        token = query.get(REVIEW_PARAM) if query is not None else None
        if token:
            claim = _read_review_token(token)  # HMAC only, no query
            if claim is None:
                _unsigned_token_ignored()
            else:
                audit('review_sandbox_denied', result='denied', reason='schema', target_id=claim[0])
    version = _preview_theme(request, tenant)
    if version is not None:
        _set_flags(request, runs_js=preview_runs_js(request, version), js_version_id=version.pk, uncacheable=True)
        return version
    return pinned_theme(tenant)


def active_theme():
    """The theme version being rendered: the one the middleware set for this request (or what the loader fell back to
    when it could not be served), else the store's pin."""
    value = _active.get()
    if value is _UNSET:
        return pinned_theme()
    state = _state.get()
    if state and value is not None and value.pk in state['fallbacks']:
        return state['fallbacks'][value.pk]
    return value


def new_request_state(sandbox=False):
    """A fresh per-request state (see _state)."""
    return {'fallbacks': {}, 'sandbox': sandbox, 'served': _UNSET, 'templates': {}}


def request_templates():
    """This request's compiled theme templates, {(absolute file path, template class): Template}, or None outside a
    request. Keyed by the file, whose path names the theme version (packages are immutable), so a request never gets
    another version's template, and nothing outlives the request (each request reads the theme afresh, as before)."""
    state = _state.get()
    return state.get('templates') if state is not None else None


def request_fallbacks():
    """This request's fallback map (version id -> served version or None), or None outside a request."""
    state = _state.get()
    return state['fallbacks'] if state is not None else None


def is_sandbox_render():
    state = _state.get()
    return bool(state and state['sandbox'])


def record_served(version):
    """Called by the loader with the version whose templates it uses (None: platform templates)."""
    state = _state.get()
    if state is not None:
        state['served'] = version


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
        state = new_request_state(sandbox=bool(getattr(request, 'theme_review_sandbox', False)))
        state_token = _state.set(state)
        try:
            try:
                response = self.get_response(request)
            except ReviewSandboxUnavailable:  # direct callers; real requests go through process_exception
                response = review_unavailable_response()
            if getattr(request, '_theme_uncacheable', False) and isinstance(response, HttpResponseBase):
                add_never_cache_headers(response)
            return response
        finally:
            served = state['served'] if state['served'] is not _UNSET else active_theme()
            request.theme_served_version_id = served.pk if served is not None else None
            request.theme_served_tier = served.theme.tier if served is not None else None
            request.theme_served_asset = (None if served is None else ServedAsset(
                served.theme.name, served.version, served.status, served.theme.owner_tenant_id))
            _state.reset(state_token)
            _active.reset(token)

    def process_exception(self, request, exception):
        if isinstance(exception, ReviewSandboxUnavailable):
            return review_unavailable_response()
        return None


def review_unavailable_response():
    """Plain text, no template: a template load would only hit the unavailable version again."""
    response = HttpResponse(REVIEW_UNAVAILABLE, status=503, content_type='text/plain; charset=utf-8')
    add_never_cache_headers(response)
    return response
