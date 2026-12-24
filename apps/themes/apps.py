from django.apps import AppConfig
from django.utils.translation import gettext_lazy as _


class ThemesConfig(AppConfig):
    name = 'apps.themes'
    label = 'themes'
    verbose_name = _('Storefront themes')
    default_auto_field = 'django.db.models.AutoField'

    def ready(self):
        from apps.themes import checks  # noqa: F401  (registers the system checks)
        from apps.themes import signals
        signals.connect()
