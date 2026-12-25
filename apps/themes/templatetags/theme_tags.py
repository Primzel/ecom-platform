from django import template
from django.templatetags.static import static
from django.urls import reverse

from apps.themes.assets import clean_asset_path, theme_asset_url
from apps.themes.models import Theme
from apps.themes.resolver import active_theme

register = template.Library()


def preview_asset_url(theme_version, path):
    """URL of a file of an unreviewed store-tier version: served only to its uploader and the reviewer
    (apps.themes.views.preview_asset), never published."""
    return reverse('theme-preview-asset', kwargs={'version_id': theme_version.pk, 'path': clean_asset_path(path)})


@register.simple_tag
def theme_static(path):
    """URL of a file in the active theme's static/ folder: <THEME_ASSET_URL><name>/<version>/<path>. A store-tier
    version that is not approved yet has no published files: its URL is the authenticated preview one."""
    theme_version = active_theme()
    if theme_version is None:
        return static(path)
    if theme_version.theme.tier == Theme.TIER_STORE and not theme_version.is_approved:
        return preview_asset_url(theme_version, path)
    return theme_asset_url(theme_version.theme.name, theme_version.version, path)
