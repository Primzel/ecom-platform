"""Template loader for external themes. Lookup order stays fixed: the active theme version, then the platform's
templates/ (next loader), then app templates.

Never wrap this loader in django.template.loaders.cached.Loader: that caches by template name only and would serve
one store's theme to another. Templates are read from the local disk cache on each render, as before.
"""
from django.template.loaders.filesystem import Loader as FileSystemLoader

from apps.themes.cache import get_cache
from apps.themes.resolver import active_theme


class ThemeTemplateLoader(FileSystemLoader):
    def get_dirs(self):
        theme_version = active_theme()
        if theme_version is None:
            return []
        # ThemeUnavailable propagates: a clean error is better than silently rendering another theme.
        return [str(get_cache().ensure(theme_version) / 'templates')]
