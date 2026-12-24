"""Template loader for external themes. Lookup order stays fixed: the active theme version, then the platform's
templates/ (next loader), then app templates.

Never wrap this loader in django.template.loaders.cached.Loader: that caches by template name only and would serve
one store's theme to another. Templates are read from the local disk cache on each request, as before (within one
request, once per file: resolver.request_templates). The compiled Template is reused across requests only for the
same bytes at the same path, by the same template class and engine (apps.themes.compiled_cache), so a changed file is
always compiled afresh.

Templates found in a store-tier theme are built as StoreTierTemplate (apps.themes.safe_template): reduced context,
guarded variable lookups. Platform and partner theme templates, and every platform template, stay plain Templates.
Any tier other than platform or partner is treated as store tier (deny by default).

Unavailable versions: a platform or partner version that cannot be fetched or verified raises (a clean error is better
than silently rendering another theme). A store-tier version falls back instead, so shoppers never get a 500 because
of a store's theme: to the store's live pin (when the failing version was a preview), then the pin's previous
version, each only if it still passes the pin rules (approved, allowed for this store and, for a store theme, owned by
it), then the platform templates. The fallback is logged (version id and schema), audited once per request
(`cache_fallback result=error reason=<error class>`) and remembered for the rest of the request, so {% theme_static %}
follows it. It costs queries only when ensure() has failed. Outside a request (emails, commands) the fallback is
remembered per thread for OUTSIDE_REQUEST_MEMO_SECONDS, so one render logs and audits it once ({% theme_static %} does
not follow it there).

A reviewer sandbox render never falls back: ReviewSandboxUnavailable propagates and the middleware answers 503.

On a store-tier store, payment templates (settings.THEME_STORE_PLATFORM_TEMPLATES) and every name outside
settings.THEME_STORE_TEMPLATE_ALLOW (or inside THEME_STORE_REFUSED_TEMPLATES) are never looked up in the theme: the
platform's own are served.

Every resolution is recorded with resolver.record_served(), which becomes `request.theme_served_version_id` and
`request.theme_served_tier` (the CSP contract; see apps.themes.resolver).
"""
import logging
import threading
import time

from django.core.exceptions import SuspiciousFileOperation
from django.db import connection
from django.template import Origin, Template, TemplateDoesNotExist
from django.template.loaders.filesystem import Loader as FileSystemLoader
from django.utils._os import safe_join
from django_tenants.utils import get_public_schema_name

from apps.themes import compiled_cache
from apps.themes.audit import audit
from apps.themes.cache import get_cache
from apps.themes.errors import ReviewSandboxUnavailable, ThemeError
from apps.themes.models import Theme
from apps.themes.resolver import (active_theme, is_sandbox_render, record_served, request_fallbacks,
                                  request_templates)
from apps.themes.safe_template import StoreTierTemplate
from apps.themes.store_validate import is_platform_template, is_store_template_allowed

logger = logging.getLogger(__name__)

_TRUSTED_TIERS = frozenset({Theme.TIER_PLATFORM, Theme.TIER_PARTNER})
OUTSIDE_REQUEST_MEMO_SECONDS = 30
_outside = threading.local()


def _templates_dir(theme_version):
    return str(get_cache().ensure(theme_version) / 'templates')


def _outside_memo():
    memo = getattr(_outside, 'entries', None)
    if memo is None:
        memo = _outside.entries = {}
    return memo


def _serving(theme_version):
    """(the version actually served, its template folders), recorded for the request. Platform templates: (None, [])."""
    served, dirs = _resolve_dirs(theme_version)
    record_served(served)
    return served, dirs


def _resolve_dirs(theme_version):
    if theme_version is None:
        return None, []
    outside_key = None
    if request_fallbacks() is None:  # outside a request: a recent fallback for this version is reused
        outside_key = (getattr(connection, 'schema_name', '-'), theme_version.pk)
        entry = _outside_memo().get(outside_key)
        if entry is not None and entry[0] >= time.monotonic():
            return entry[1], entry[2]
    try:
        return theme_version, [_templates_dir(theme_version)]
    except ThemeError as error:
        if theme_version.theme.tier in _TRUSTED_TIERS:
            raise  # platform and partner versions keep raising
        if is_sandbox_render():
            record_served(None)
            logger.warning('Store theme version %s under review is unavailable on schema %s.', theme_version.pk,
                           getattr(connection, 'schema_name', '-'))
            raise ReviewSandboxUnavailable('The theme version under review could not be loaded.') from error
        served, dirs = _fall_back(theme_version, error)
        if outside_key is not None:
            _outside_memo()[outside_key] = (time.monotonic() + OUTSIDE_REQUEST_MEMO_SECONDS, served, dirs)
        return served, dirs


def _pinnable(tenant, theme_version):
    """The normal pin rules: approved, allowed for this store and, for a store theme, owned by this store."""
    from apps.themes.models import TenantThemeAllowance, ThemeVersion
    if not theme_version.is_approved:
        return False
    if not TenantThemeAllowance.objects.filter(tenant=tenant, theme_id=theme_version.theme_id).exists():
        return False
    if theme_version.theme.tier in _TRUSTED_TIERS:
        return True
    return ThemeVersion.objects.for_store(tenant).filter(pk=theme_version.pk).exists()


def _fall_back(failed, error):
    from apps.themes.models import TenantThemePin
    tenant = getattr(connection, 'tenant', None)
    schema = getattr(connection, 'schema_name', '-')
    logger.warning('Store theme version %s is unavailable on schema %s; falling back.', failed.pk, schema)
    served, dirs = None, []
    if tenant is not None and schema != get_public_schema_name():
        pin = TenantThemePin.objects.select_related('version__theme', 'previous_version__theme').filter(
            tenant=tenant).first()
        candidates = [] if pin is None else [pin.version, pin.previous_version]
        for candidate in candidates:
            if candidate is None or candidate.pk == failed.pk or not _pinnable(tenant, candidate):
                continue
            try:
                dirs = [_templates_dir(candidate)]
            except ThemeError:
                logger.warning('Fallback theme version %s is unavailable on schema %s.', candidate.pk, schema)
                continue
            served = candidate
            break
    fallbacks = request_fallbacks()
    if fallbacks is not None:
        fallbacks[failed.pk] = served
    audit('cache_fallback', theme=failed.theme.name, version=failed.version, result='error',
          reason=type(error).__name__, to_theme=served.theme.name if served else '-',
          to_version=served.version if served else '-')
    return served, dirs


class ThemeTemplateLoader(FileSystemLoader):
    def get_dirs(self):
        return _serving(active_theme())[1]

    def get_template(self, template_name, skip=None):
        # Django's Loader.get_template, with the active theme resolved once, so the folder searched and the template
        # class chosen always come from the same (served) theme version.
        theme_version, dirs = _serving(active_theme())
        guarded = theme_version is not None and theme_version.theme.tier not in _TRUSTED_TIERS
        if guarded and (is_platform_template(template_name) or not is_store_template_allowed(template_name)):
            # Payment templates (THEME_STORE_PLATFORM_TEMPLATES): never from a store theme; the next loader serves the
            # platform's own (PCI DSS 6.4.3, and they hold nonced inline scripts). Likewise any name outside
            # THEME_STORE_TEMPLATE_ALLOW (dashboard, admin, error, email templates...): the platform's is served, even
            # if a store package somehow holds one (AC-6, SC-18).
            raise TemplateDoesNotExist(template_name, tried=[])
        template_class = StoreTierTemplate if guarded else Template
        compiled = request_templates()
        tried = []
        for origin in self._sources(template_name, dirs):
            if skip is not None and origin in skip:
                tried.append((origin, 'Skipped to avoid recursion'))
                continue
            request_key = (origin.name, template_class)
            if compiled is not None and request_key in compiled:
                return compiled[request_key]  # read and checked earlier in this request
            try:
                contents = self.get_contents(origin)
            except TemplateDoesNotExist:
                tried.append((origin, 'Source does not exist'))
                continue
            key = (origin.name, compiled_cache.digest(contents), template_class, self.engine)
            template = compiled_cache.get(key)
            if template is None:
                template = template_class(contents, origin, origin.template_name, self.engine)
                compiled_cache.put(key, template)
            if compiled is not None:
                compiled[request_key] = template
            return template
        raise TemplateDoesNotExist(template_name, tried=tried)

    def _sources(self, template_name, dirs):
        for template_dir in dirs:
            try:
                name = safe_join(template_dir, template_name)
            except SuspiciousFileOperation:
                continue
            yield Origin(name=name, template_name=template_name, loader=self)
