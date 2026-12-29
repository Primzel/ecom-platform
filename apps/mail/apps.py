from django.apps import AppConfig
from django.utils.translation import gettext_lazy as _


class MailConfig(AppConfig):
    """Outgoing mail: the platform default SMTP server, encryption for stored SMTP passwords, outbound checks and
    the mail backend that picks the store's server, the platform default or the environment per connection."""
    name = 'apps.mail'
    label = 'mail'
    verbose_name = _('Mail')
    default_auto_field = 'django.db.models.AutoField'
