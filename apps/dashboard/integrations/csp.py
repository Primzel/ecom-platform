"""Content-Security-Policy for storefront pages, built from the tags that page is allowed to run.

Pages rendered with a store-tier theme (store-uploaded code, SC-18, AC-6, SC-7) get a stricter, always enforcing
policy (store_theme_policy):
- `'self'` is never a script or style source: script-src is the static source (static_source: the real static base
  of the store's static storage, on S3 `<bucket>/<store>/static/`, never the media prefix `<store>/`; dropped if it is
  not a plain URL prefix), the nonce (platform inline script only: store templates cannot carry inline script), the
  base sources (ajax.googleapis.com narrowed to JQUERY_CDN_PREFIX) and at most ONE theme asset prefix, the served
  version's own. So an approved v1.0.0 page can never load another version's or another store's files
  (/theme-assets/<name>/1.0.1/app.js);
- the theme prefix is a script source only in the GENERAL zone (catalogue, basket, CMS pages), never on login,
  registration, account, checkout or payment pages, and never in a dashboard-capable session, except the uploader
  previewing their own version. It is the published prefix for an approved version owned by this store, and the
  authenticated preview prefix (/theme-preview-assets/<id>/) for the uploader's preview or the reviewer's sandbox of
  an unreviewed version;
- default-src 'self', img-src ('self', data:, the static and media origins), font-src, style-src (the static source, the
  theme prefix outside PAYMENT, 'unsafe-inline' for style attributes; store templates cannot contain <style>),
  frame-ancestors 'self' and form-action are always set.
Residual risk (documented in docs/themes.md): reviewed store JS can still reach the store's own origin ('self' in
connect-src, img-src and default-src), so same-origin requests ride the visitor's cookies; the real fix is a separate
cookieless asset origin (follow-up).
"""
import logging
import re
import secrets
from urllib.parse import quote, unquote, urlsplit

from django.conf import settings
from django.contrib.staticfiles.storage import HashedFilesMixin
from django.core.exceptions import ImproperlyConfigured
from django.core.files.storage import storages
from django.db import connection
from django.urls import reverse
from storages.backends.s3boto3 import S3Boto3Storage

from apps.dashboard.integrations import zones
from apps.themes.errors import ManifestInvalid
from apps.themes.manifest import check_name_version
from apps.themes.models import ThemeVersion

# The jQuery build templates/oscar/base.html loads. In the restricted (staff-safe / payment) store list the host-wide
# base source is narrowed to it: ajax.googleapis.com also serves old AngularJS builds, a known CSP bypass gadget.
JQUERY_CDN_PREFIX = 'https://ajax.googleapis.com/ajax/libs/jquery/3.6.0/'
_RESTRICTED_NARROWING = {'https://ajax.googleapis.com': JQUERY_CDN_PREFIX}

BUCKET_RE = re.compile(r'[a-z0-9][a-z0-9.-]{1,62}')

# A static source the header may carry: http(s), a plain host (no userinfo), optional port, and a path of unreserved
# characters, '!', '(', ')', '/' and %XX escapes, ending in '/'. Tenant names end up in the path: ';' or ',' would
# start a new directive or policy, quotes and whitespace new sources, so anything else is dropped (fail closed).
STATIC_SOURCE_RE = re.compile(r"https?://[A-Za-z0-9](?:[A-Za-z0-9.-]*[A-Za-z0-9])?(?::[0-9]{1,5})?"
                              r"/(?:[A-Za-z0-9._~!()/-]|%[0-9A-Fa-f]{2})*/")
_STATIC_PROBE = 'csp-probe'
# Schemas whose dropped static source was already logged in this process (once per store, not per request).
_static_warned = set()
_STATIC_WARNED_MAX = 10000

log = logging.getLogger('primzel.logger')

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


def build_policy(nonce, zone, tags, script_base=None, form_action=None, extra=None):
    """`script_base` replaces the default base script sources ('self', nonce, base sources); payment and integration
    sources are then added by the zone rules as usual. `form_action` adds a form-action directive. `extra` is a
    callable (connect sources, frame sources) -> [(directive, values)] appended before report-uri. None (all three)
    keeps the policy platform and partner pages have always had."""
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
                  ('object-src', ["'none'"]), ('base-uri', ["'self'"])]
    if extra is not None:
        directives += extra(connect, frame)
    directives.append(('report-uri', [reverse('csp-report')]))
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


def assets_overlap_static(origin='http://acme-test.invalid', static_base=None):
    """True when THEME_ASSET_URL lies under the static base, so the static source would admit store theme files.
    `static_base` is the real static base of a request (static_source); without one (the system check, which has no
    tenant) STATIC_URL is compared."""
    def absolute(base):
        if base.startswith('//'):
            base = 'http:' + base
        base = base if base.startswith(('http://', 'https://')) else origin + '/' + base.lstrip('/')
        return base if base.endswith('/') else base + '/'
    static = static_base if static_base is not None else settings.STATIC_URL
    return absolute(settings.THEME_ASSET_URL).startswith(absolute(static))


def _storage_url(name):
    """The configured static storage's URL for `name`, before ManifestFilesMixin's hashing (no manifest lookup) and
    before its unquoting (HashedFilesMixin returns unquoted URLs; browsers request the encoded one)."""
    storage = storages['staticfiles']
    if isinstance(storage, HashedFilesMixin):
        return super(HashedFilesMixin, storage).url(name)
    return storage.url(name)


def _is_store_key_prefix(storage, base):
    """On S3 the base path must be exactly `[/<bucket>]/<location>/` (path-style URLs carry the bucket as one
    segment): no extra segments, and the storage's own key prefix, so it can't be another store's folder."""
    if not isinstance(storage, S3Boto3Storage):
        return True
    location = storage.location.strip('/')  # ImproperlyConfigured for a name that is not one path segment
    suffix = '/' + location + '/' if location else '/'
    path = unquote(urlsplit(base).path)
    if not path.endswith(suffix):
        return False
    prefix = path[:-len(suffix)]
    return prefix == '' or (prefix.startswith('/') and len(prefix) > 1 and '/' not in prefix[1:])


def _static_dropped():
    key = getattr(connection, 'schema_name', None)
    if key not in _static_warned:
        if len(_static_warned) >= _STATIC_WARNED_MAX:
            _static_warned.clear()
        _static_warned.add(key)
        log.warning('Store theme CSP: the static storage URL is not a plain URL prefix; static source dropped.')
    return None


def static_source(request):
    """The static source for store-tier script-src and style-src: the real base URL of the current tenant's static
    storage when it produces absolute URLs (S3: `<bucket>/<store>/static/`, never the media prefix `<store>/`), else
    STATIC_URL on this site. Always ends in '/'. None when the base is not a plain URL prefix, when the store name
    is not one path segment (the storage refuses it) or when an S3 path is not `[/<bucket>]/<store>/static/`: the
    source is dropped rather than emitted, with a warning (no tenant data) once per store per process. No queries
    beyond the storage's own tenant cache."""
    try:
        storage = storages['staticfiles']
        url = _storage_url(_STATIC_PROBE)
        parts = urlsplit(url)
        if not parts.scheme and not parts.netloc:  # relative: a local storage served by this site
            base = _absolute_prefix(request, settings.STATIC_URL)
        elif url.endswith('/' + _STATIC_PROBE):
            base = url[:-len(_STATIC_PROBE)]
            if base.startswith('//'):
                base = request.scheme + ':' + base
            if not _is_store_key_prefix(storage, base):
                base = None
        else:
            base = None  # a query string (signed URL) or fragment: no fixed prefix
    except ImproperlyConfigured:  # backends.storage_backends.store_segment refused the store name
        base = None
    if base is None or not STATIC_SOURCE_RE.fullmatch(base):
        return _static_dropped()
    return base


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


def preview_asset_prefix(request, version_id):
    """The authenticated preview prefix of an unreviewed store-tier version (apps.themes.views.preview_asset)."""
    path = reverse('theme-preview-asset', kwargs={'version_id': version_id, 'path': 'x'})[:-1]
    return _absolute_prefix(request, path)


def _version_prefix(request, version_id, name, number, status):
    """Published prefix for an approved version, the authenticated preview prefix for any other."""
    try:
        check_name_version(name, number)
    except ManifestInvalid:
        return None  # fail closed: no theme files
    if status == ThemeVersion.STATUS_APPROVED:
        return _asset_prefix(request, name, number)
    return preview_asset_prefix(request, version_id)


def _served_asset(request):
    asset = getattr(request, 'theme_served_asset', None)
    return asset if isinstance(asset, tuple) and len(asset) == 4 else None


def _uploader_prefix(request):
    """The served version's prefix when the uploader's JS binding names exactly that version, else None."""
    js_version_id = getattr(request, 'theme_preview_js_version_id', None)
    served_id = getattr(request, 'theme_served_version_id', None)
    if js_version_id is None or js_version_id != served_id:
        return None  # no binding, or the loader fell back to another version
    version = (ThemeVersion.objects.for_store(getattr(connection, 'tenant', None))
               .select_related('theme').filter(pk=served_id).first())
    if version is None:
        return None
    return _version_prefix(request, version.pk, version.theme.name, version.version, version.status)


def _sandbox_prefix(request):
    """The reviewer sandbox: the version the signed claim names, when it is the one served."""
    served_id = getattr(request, 'theme_served_version_id', None)
    asset = _served_asset(request)
    if (getattr(request, 'theme_review_sandbox', False) is not True or served_id is None or asset is None
            or getattr(request, 'theme_sandbox_version_id', None) != served_id):
        return None
    return _version_prefix(request, served_id, asset.name, asset.version, asset.status)


def _live_prefix(request):
    """The published prefix of the served version: approved and owned by this store (read from the request, no
    query). Anything else (an unreviewed preview for a publisher, another store's id) gets no prefix."""
    asset = _served_asset(request)
    tenant = getattr(connection, 'tenant', None)
    if asset is None or asset.status != ThemeVersion.STATUS_APPROVED or tenant is None \
            or asset.owner_id != tenant.pk:
        return None
    return _version_prefix(request, getattr(request, 'theme_served_version_id', None), asset.name, asset.version,
                           asset.status)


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


def store_theme_sources(request, nonce, zone, verified=True):
    """(script-src, style-src, theme prefix or None) for a page rendered with a store-tier theme.

    `verified` is False when the templates were not rendered before this ran (a streaming response): the served
    version is unknown, so no theme prefix is ever added."""
    _static, script, style, prefix = _store_theme_sources(request, nonce, zone, verified)
    return script, style, prefix


def _store_theme_sources(request, nonce, zone, verified):
    static = static_source(request)
    # Also a system check against STATIC_URL (integrations.E002); here against the real static base.
    if assets_overlap_static(origin=_origin(request), static_base=static):
        raise ImproperlyConfigured('THEME_ASSET_URL must not be under the static files URL.')
    statics = [static] if static is not None else []
    script = statics + ["'nonce-{}'".format(nonce)]
    script += [_RESTRICTED_NARROWING.get(source, source) for source in settings.INTEGRATIONS_CSP_BASE_SCRIPT_SOURCES]
    style = statics + ["'unsafe-inline'"]
    if not verified:
        return static, script, style, None
    js_version_id = getattr(request, 'theme_preview_js_version_id', None)
    if js_version_id is not None and js_version_id == getattr(request, 'theme_served_version_id', None):
        prefix, js_allowed = _uploader_prefix(request), True  # the uploader previewing their own version
    else:
        prefix = _sandbox_prefix(request) or _live_prefix(request)
        js_allowed = prefix is not None and not is_dashboard_session(request)
    if prefix is not None:
        if zone == zones.GENERAL and js_allowed:
            script.append(prefix)
        if not _is_payment(zone):
            style.append(prefix)
    return static, script, style, prefix


def _origin_of(url):
    if not isinstance(url, str) or not url:
        return None
    if url.startswith('//'):
        url = 'https:' + url
    parts = urlsplit(url)
    if parts.scheme in ('http', 'https') and parts.netloc:
        return '{}://{}'.format(parts.scheme, parts.netloc)
    return None


def store_img_sources(request, static=None):
    """img-src for store-tier pages: this site, data: URIs, the static and media origins and, when media is on this
    store's own S3 bucket, that bucket only (no wildcard bucket host: that would let theme JS send data to any
    bucket), plus THEME_STORE_CSP_IMG_SOURCES."""
    sources = ["'self'", 'data:']
    for base in (settings.STATIC_URL, getattr(settings, 'MEDIA_URL', None)):
        origin = _origin_of(base)
        if origin:
            sources.append(origin)
    custom = getattr(settings, 'AWS_S3_CUSTOM_DOMAIN', None)
    if custom:
        sources.append('https://' + custom.strip('/'))
    backend = (getattr(settings, 'STORAGES', {}).get('default') or {}).get('BACKEND', '')
    if backend.endswith('MediaStorage'):
        endpoint = _origin_of(getattr(settings, 'AWS_S3_ENDPOINT_URL', None))
        bucket = getattr(getattr(connection, 'tenant', None), 's3_bucket_name', None)
        if endpoint:
            sources.append(endpoint)
        elif bucket and BUCKET_RE.fullmatch(bucket):
            region = getattr(settings, 'AWS_S3_REGION_NAME', None)
            sources.append('https://{}.s3.amazonaws.com'.format(bucket))
            if region and BUCKET_RE.fullmatch(region):
                sources.append('https://{}.s3.{}.amazonaws.com'.format(bucket, region))
    if static is not None:  # images the platform CSS references, on the static base (static_source)
        sources.append(static)
    sources += list(getattr(settings, 'THEME_STORE_CSP_IMG_SOURCES', ()))
    return sources


def store_theme_policy(request, nonce, zone, tags, verified=True):
    """The whole header value for a page rendered with a store-tier theme (see the module docstring)."""
    static, script, style, prefix = _store_theme_sources(request, nonce, zone, verified)
    images = store_img_sources(request, static)
    fonts = ["'self'", 'data:'] + ([static] if static is not None else [])
    fonts += [prefix] if prefix is not None and not _is_payment(zone) else []

    def extra(connect, frame):
        # Integrations' beacons (GA) are image requests to their connect hosts; payment SDKs load their own images.
        image_sources = images + [source for source in connect if source != "'self'"]
        return [('default-src', ["'self'"]), ('style-src', style), ('img-src', image_sources), ('font-src', fonts),
                ('frame-ancestors', ["'self'"])]

    return build_policy(nonce, zone, tags, script, form_action=store_form_action(zone), extra=extra)
