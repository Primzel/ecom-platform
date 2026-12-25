from django.db import models
from django.utils.translation import gettext_lazy as _


class StoreThemeAccess(models.Model):
    """No table. Carries the store-schema permissions for custom themes."""

    class Meta:
        managed = False
        default_permissions = ()
        permissions = [
            ('upload_store_theme', _('Can upload, preview and submit custom themes')),
            ('publish_store_theme', _('Can make approved custom themes live and roll them back')),
        ]
