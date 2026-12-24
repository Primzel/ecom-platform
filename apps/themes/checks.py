"""System checks for the themes app."""
from django.conf import settings
from django.core.checks import Error, register


@register()
def check_store_tag_libraries(app_configs=None, **kwargs):
    """A store theme may only load a subset of what platform themes may load."""
    extra = sorted(set(settings.THEME_STORE_ALLOWED_TAG_LIBRARIES) - set(settings.THEME_ALLOWED_TAG_LIBRARIES))
    if not extra:
        return []
    return [Error(
        'THEME_STORE_ALLOWED_TAG_LIBRARIES must be a subset of THEME_ALLOWED_TAG_LIBRARIES; '
        f'not allowed for platform themes: {", ".join(extra)}.',
        id='themes.E001')]
