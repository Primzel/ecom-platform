"""Template loader for external themes. Lookup order stays fixed: the active theme version, then the platform's
templates/ (next loader), then app templates.

Never wrap this loader in django.template.loaders.cached.Loader: that caches by template name only and would serve
one store's theme to another. Templates are read from the local disk cache on each render, as before.

Templates found in a store-tier theme are built as StoreTierTemplate (apps.themes.safe_template): reduced context,
guarded variable lookups. Platform and partner theme templates, and every platform template, stay plain Templates.
Any tier other than platform or partner is treated as store tier (deny by default).
"""
from django.core.exceptions import SuspiciousFileOperation
from django.template import Origin, Template, TemplateDoesNotExist
from django.template.loaders.filesystem import Loader as FileSystemLoader
from django.utils._os import safe_join

from apps.themes.cache import get_cache
from apps.themes.models import Theme
from apps.themes.resolver import active_theme
from apps.themes.safe_template import StoreTierTemplate

_TRUSTED_TIERS = frozenset({Theme.TIER_PLATFORM, Theme.TIER_PARTNER})


def _theme_dirs(theme_version):
    if theme_version is None:
        return []
    # ThemeUnavailable propagates: a clean error is better than silently rendering another theme.
    return [str(get_cache().ensure(theme_version) / 'templates')]


class ThemeTemplateLoader(FileSystemLoader):
    def get_dirs(self):
        return _theme_dirs(active_theme())

    def get_template(self, template_name, skip=None):
        # Django's Loader.get_template, with the active theme resolved once, so the folder searched and the template
        # class chosen always come from the same theme version.
        theme_version = active_theme()
        guarded = theme_version is not None and theme_version.theme.tier not in _TRUSTED_TIERS
        template_class = StoreTierTemplate if guarded else Template
        tried = []
        for origin in self._sources(template_name, _theme_dirs(theme_version)):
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
