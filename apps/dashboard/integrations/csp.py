"""Content-Security-Policy for storefront pages, built from the tags that page is allowed to run.

Pages rendered with a store-tier theme (store-uploaded code, SC-18, AC-6) get two extra rules:
- the header is always enforcing, whatever INTEGRATIONS_CSP_MODE says;
- in a staff (dashboard-capable) session, and in the PAYMENT zone for everyone, `script-src` drops `'self'` (which
  admits every same-origin path, including the store theme's asset prefix) for explicit path sources: STATIC_URL,
  the nonce and the base sources (ajax.googleapis.com narrowed to JQUERY_CDN_PREFIX). The one exception is the
  uploader previewing their own version, outside PAYMENT: that version's asset prefix (and no other) is added. Store templates cannot carry inline script (upload lint), so
  the nonce only admits platform inline script.
"""
import secrets
from urllib.parse import quote, urlsplit

from django.conf import settings
from django.core.exceptions import ImproperlyConfigured
from django.db import connection
from django.urls import reverse

from apps.dashboard.integrations import zones
from apps.themes.errors import ManifestInvalid
from apps.themes.manifest import check_name_version
from apps.themes.models import ThemeVersion

# The jQuery build templates/oscar/base.html loads. In the restricted (staff-safe / payment) store list the host-wide
# base source is narrowed to it: ajax.googleapis.com also serves old AngularJS builds, a known CSP bypass gadget.
JQUERY_CDN_PREFIX = 'https://ajax.googleapis.com/ajax/libs/jquery/3.6.0/'
_RESTRICTED_NARROWING = {'https://ajax.googleapis.com': JQUERY_CDN_PREFIX}

MODES = {'report-only': 'Content-Security-Policy-Report-Only', 'enforce': 'Content-Security-Policy'}


def new_nonce():
    return secrets.token_urlsafe(16)  # 128 bits


def header_name(store_tier=False):
    if store_tier:  # store-uploaded code: always enforced
        return MODES['enforce']
    mode = settings.INTEGRATIONS_CSP_MODE
    if mode not in MODES:
        raise ImproperlyConfigured('INTEGRATIONS_CSP_MODE must be one of: ' + ', '.join(MODES))
    return MODES[mode]


def _unique(values):
    return list(dict.fromkeys(values))


def _is_payment(zone):
    return zone not in (zones.GENERAL, zones.CHECKOUT)  # PAYMENT, and any unknown zone


def build_policy(nonce, zone, tags, script_base=None, form_action=None):
    """`script_base` replaces the default base script sources ('self', nonce, base sources); payment and integration
    sources are then added by the zone rules as usual. `form_action` adds a form-action directive. None (both) keeps
    the policy platform and partner pages have always had."""
    if script_base is None:
        base = list(settings.INTEGRATIONS_CSP_BASE_SCRIPT_SOURCES)
        script = ["'self'", "'nonce-{}'".format(nonce)] + base
    else:
        script = list(script_base)
    connect, frame = ["'self'"], ["'self'"]
    if _is_payment(zone):  # PAYMENT, and any unknown zone: the strictest policy
        payment = list(settings.INTEGRATIONS_CSP_PAYMENT_SOURCES)
        script, connect, frame = script + payment, connect + payment, frame + payment
    else:
        for provider, _config in tags.integrations:
            if not provider.allowed_in(zone):  # same rule as services.active_tags
                continue
            script += provider.script_sources
            connect += provider.connect_sources
            frame += provider.frame_sources
        if zone == zones.GENERAL:  # custom scripts run on general pages only
            for row in tags.scripts:
                hosts = ['https://' + host for host in row['allowed_hosts']]
                script, connect, frame = script + hosts, connect + hosts, frame + hosts
    directives = [('script-src', script), ('connect-src', connect), ('frame-src', frame),
                  ('object-src', ["'none'"]), ('base-uri', ["'self'"]), ('report-uri', [reverse('csp-report')])]
    if form_action is not None:
        directives.append(('form-action', form_action))
    return '; '.join('{} {}'.format(name, ' '.join(_unique(values))) for name, values in directives)


# --- store-tier themes ----------------------------------------------------------------------------------------------

def _origin(request):
    return '{}://{}'.format(request.scheme, request.get_host())  # get_host is checked against ALLOWED_HOSTS


def _absolute_prefix(request, base):
    """A path source for `base` (STATIC_URL, THEME_ASSET_URL), absolute (CDN), protocol-relative (`//cdn…`, given the
    request's scheme) or relative to this site. It always ends in '/', so CSP matches it as a path prefix rather than
    one exact file."""
    if base.startswith('//'):
        base = request.scheme + ':' + base
    elif not base.startswith(('http://', 'https://')):
        base = _origin(request) + ('' if base.startswith('/') else '/') + base
    return base if base.endswith('/') else base + '/'


def assets_overlap_static(origin='http://acme-test.invalid'):
    """True when THEME_ASSET_URL lies under STATIC_URL: the STATIC_URL source would then admit store theme files."""
    def absolute(base):
        if base.startswith('//'):
            base = 'http:' + base
        base = base if base.startswith(('http://', 'https://')) else origin + '/' + base.lstrip('/')
        return base if base.endswith('/') else base + '/'
    return absolute(settings.THEME_ASSET_URL).startswith(absolute(settings.STATIC_URL))


def _asset_prefix(request, name, version):
    check_name_version(name, version)
    # Quoted as apps.themes.assets.theme_asset_url quotes it, so the source matches the URLs templates emit.
    return _absolute_prefix(request, settings.THEME_ASSET_URL) + quote(name) + '/' + quote(version) + '/'


def is_dashboard_session(request):
    """A session that can reach the dashboard: staff, superuser, or a partner user with dashboard access (Oscar lets
    those in). Store theme JS running in such a session could act on the dashboard. Reads permissions (queries) only
    for authenticated users who are neither staff nor superuser."""
    user = getattr(request, 'user', None)
    if user is None or not user.is_authenticated or not user.is_active:
        return False
    return bool(user.is_staff or user.is_superuser or user.has_perm('partner.dashboard_access'))


def _uploader_prefix(request):
    """The served version's asset prefix when the uploader's JS binding names exactly that version, else None."""
    js_version_id = getattr(request, 'theme_preview_js_version_id', None)
    served_id = getattr(request, 'theme_served_version_id', None)
    if js_version_id is None or js_version_id != served_id:
        return None  # no binding, or the loader fell back to another version
    version = (ThemeVersion.objects.for_store(getattr(connection, 'tenant', None))
               .select_related('theme').filter(pk=served_id).first())
    if version is None:
        return None
    try:
        return _asset_prefix(request, version.theme.name, version.version)
    except ManifestInvalid:
        return None  # fail closed: no theme JS


def store_form_action(zone):
    """form-action for every store-tier page: store markup (no JS needed) could otherwise wrap the page in a form that
    posts payment fields, tokens and the CSRF token off-site. 'self', plus on payment pages the Easypaisa endpoint,
    the one gateway that posts the shopper's browser cross-origin (auto_post_form.html). Stripe and PayPal post to
    checkout:preview (same origin); their SDKs use frames and popups, not form posts."""
    sources = ["'self'"]
    if _is_payment(zone):
        from primzel.payment_gateways.gateway.easypaisa.client import endpoint_url
        endpoint = endpoint_url()
        if endpoint:
            parts = urlsplit(endpoint)
            sources.append('{}://{}'.format(parts.scheme, parts.netloc))
    return sources


def store_theme_script_policy(request, nonce, zone, verified=True):
    """Base script-src for a page rendered with a store-tier theme, or None to keep the normal base.

    Store theme JS never runs in a dashboard-capable session (except the uploader previewing their own version) or on
    payment pages. `verified` is False when the templates were not rendered before this ran (a streaming response):
    the served version is unknown, so no store prefix is ever added."""
    if not _is_payment(zone) and not is_dashboard_session(request):
        return None  # a shopper outside PAYMENT: 'self', nonce and integrations, enforced
    if assets_overlap_static():  # also a system check (integrations.E002); never admit store files via STATIC_URL
        raise ImproperlyConfigured('THEME_ASSET_URL must not be under STATIC_URL.')
    sources = [_absolute_prefix(request, settings.STATIC_URL), "'nonce-{}'".format(nonce)]
    sources += [_RESTRICTED_NARROWING.get(source, source) for source in settings.INTEGRATIONS_CSP_BASE_SCRIPT_SOURCES]
    if verified and not _is_payment(zone):
        prefix = _uploader_prefix(request)
        if prefix is not None:
            sources.append(prefix)
    return sources
