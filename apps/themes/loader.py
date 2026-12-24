"""Template loader for external themes. Lookup order stays fixed: the active theme version, then the platform's
templates/ (next loader), then app templates.

Never wrap this loader in django.template.loaders.cached.Loader: that caches by template name only and would serve
one store's theme to another. Templates are read from the local disk cache on each render, as before.

Templates found in a store-tier theme are built as StoreTierTemplate (apps.themes.safe_template): reduced context,
guarded variable lookups. Platform and partner theme templates, and every platform template, stay plain Templates.
Any tier other than platform or partner is treated as store tier (deny by default).

Unavailable versions: a platform or partner version that cannot be fetched or verified raises (a clean error is better
than silently rendering another theme). A store-tier version falls back instead, so shoppers never get a 500 because
of a store's theme: to the store's live pin (when the failing version was a preview), then the pin's previous
version, each only if it still passes the pin rules (approved, allowed for this store and, for a store theme, owned by
it), then the platform templates. The fallback is logged (version id and schema), audited once per request
(`cache_fallback result=error`) and remembered for the rest of the request, so {% theme_static %} follows it. It costs
queries only when ensure() has failed.
"""
import logging

from django.core.exceptions import SuspiciousFileOperation
from django.db import connection
from django.template import Origin, Template, TemplateDoesNotExist
from django.template.loaders.filesystem import Loader as FileSystemLoader
from django.utils._os import safe_join
from django_tenants.utils import get_public_schema_name

from apps.themes.audit import audit
from apps.themes.cache import get_cache
from apps.themes.errors import ThemeError
from apps.themes.models import Theme
from apps.themes.resolver import active_theme, request_fallbacks
from apps.themes.safe_template import StoreTierTemplate

logger = logging.getLogger(__name__)

_TRUSTED_TIERS = frozenset({Theme.TIER_PLATFORM, Theme.TIER_PARTNER})


def _templates_dir(theme_version):
    return str(get_cache().ensure(theme_version) / 'templates')


def _serving(theme_version):
    """(the version actually served, its template folders). Platform templates only: (None, [])."""
    if theme_version is None:
        return None, []
    try:
        return theme_version, [_templates_dir(theme_version)]
    except ThemeError:
        if theme_version.theme.tier in _TRUSTED_TIERS:
            raise  # platform and partner versions keep raising
        return _fall_back(theme_version)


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


def _fall_back(failed):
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
          to_theme=served.theme.name if served else '-', to_version=served.version if served else '-')
    return served, dirs


class ThemeTemplateLoader(FileSystemLoader):
    def get_dirs(self):
        return _serving(active_theme())[1]

    def get_template(self, template_name, skip=None):
        # Django's Loader.get_template, with the active theme resolved once, so the folder searched and the template
        # class chosen always come from the same (served) theme version.
        theme_version, dirs = _serving(active_theme())
        guarded = theme_version is not None and theme_version.theme.tier not in _TRUSTED_TIERS
        template_class = StoreTierTemplate if guarded else Template
        tried = []
        for origin in self._sources(template_name, dirs):
            if skip is not None and origin in skip:
                tried.append((origin, 'Skipped to avoid recursion'))
                continue
            try:
                contents = self.get_contents(origin)
            except TemplateDoesNotExist:
                tried.append((origin, 'Source does not exist'))
                continue
            return template_class(contents, origin, origin.template_name, self.engine)
        raise TemplateDoesNotExist(template_name, tried=tried)

    def _sources(self, template_name, dirs):
        for template_dir in dirs:
            try:
                name = safe_join(template_dir, template_name)
            except SuspiciousFileOperation:
                continue
            yield Origin(name=name, template_name=template_name, loader=self)
