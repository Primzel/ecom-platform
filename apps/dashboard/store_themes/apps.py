from django.apps import AppConfig
from django.utils.translation import gettext_lazy as _


class StoreThemesConfig(AppConfig):
    name = 'apps.dashboard.store_themes'
    label = 'store_themes'
    verbose_name = _('Custom themes')
    default_auto_field = 'django.db.models.BigAutoField'
