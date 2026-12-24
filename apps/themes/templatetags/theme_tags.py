from django import template
from django.templatetags.static import static

from apps.themes.assets import theme_asset_url
from apps.themes.resolver import active_theme

register = template.Library()


@register.simple_tag
def theme_static(path):
    """URL of a file in the active theme's static/ folder: <THEME_ASSET_URL><name>/<version>/<path>."""
    theme_version = active_theme()
    if theme_version is None:
        return static(path)
    return theme_asset_url(theme_version.theme.name, theme_version.version, path)
