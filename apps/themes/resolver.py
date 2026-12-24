"""Which theme version the current request renders with.

Order: a staff user's preview (their session), then the store's pin, then, during the transition only, the legacy
`Tenant.template_dir_name` (newest approved version of a theme with that name), then none (platform templates only).

The pin is read from the database once per request (one indexed query), not cached: this deployment has no shared
cache, and a per-process cache would let some workers serve an old theme after a change. Every worker and instance
sees a pin change on its next request.

ActiveThemeMiddleware resolves once per request and stores the result in a context variable, which the template
loader and {% theme_static %} read. Outside a request (emails from Celery, management commands) the store's pin is
used, never a preview.
"""
import contextvars

from django.db import connection
from django_tenants.utils import get_public_schema_name

from apps.themes.manifest import semver_key
from apps.themes.models import Theme, ThemeVersion

_UNSET = object()

_active = contextvars.ContextVar('active_theme', default=_UNSET)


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


def _preview_theme(request, tenant):
    from apps.themes.models import TenantThemeAllowance
    from apps.themes.services import PREVIEW_SESSION_KEY
    session = getattr(request, 'session', None)
    user = getattr(request, 'user', None)
    if session is None or user is None:
        return None
    pk = session.get(PREVIEW_SESSION_KEY)
    if pk is None or not (user.is_authenticated and user.is_active and user.is_staff):
        return None
    version = ThemeVersion.objects.select_related('theme').filter(
        pk=pk, status=ThemeVersion.STATUS_APPROVED).first()
    if version is None or not TenantThemeAllowance.objects.filter(tenant=tenant, theme_id=version.theme_id).exists():
        session.pop(PREVIEW_SESSION_KEY, None)
        return None
    return version


def resolve(request):
    """The theme version for a request: preview, then pin, then legacy, then None."""
    tenant = getattr(connection, 'tenant', None)
    if tenant is None or tenant.schema_name == get_public_schema_name():
        return None
    return _preview_theme(request, tenant) or pinned_theme(tenant)


def active_theme():
    """The theme version being rendered: the one the middleware set for this request, else the store's pin."""
    value = _active.get()
    if value is _UNSET:
        return pinned_theme()
    return value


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
        try:
            return self.get_response(request)
        finally:
            _active.reset(token)
