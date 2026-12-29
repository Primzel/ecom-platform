"""Mail server settings. MailServerFields is shared by the platform default (here, public schema only) and each
store's own server (apps.dashboard.settings.models.StoreMailSettings, in the store's schema).

Passwords are encrypted under MAIL_SECRET_KEYS and are write-only: pages and APIs show only `password_set`.
"""
from django.db import models
from django.db.models import Q
from django.utils.translation import gettext_lazy as _

from apps.mail.crypto import EncryptedTextField


class MailServerFields(models.Model):
    SINGLETON_PK = 1
    SECURITY_STARTTLS, SECURITY_SSL = 'starttls', 'ssl'
    SECURITY_CHOICES = [(SECURITY_STARTTLS, _('STARTTLS')), (SECURITY_SSL, _('SSL/TLS'))]

    enabled = models.BooleanField(_('Enabled'), default=False)
    host = models.CharField(_('Host'), max_length=253, blank=True)
    port = models.PositiveIntegerField(_('Port'), default=587)
    security = models.CharField(_('Security'), max_length=10, choices=SECURITY_CHOICES, default=SECURITY_STARTTLS)
    username = models.CharField(_('Username'), max_length=254, blank=True)
    password = EncryptedTextField(_('Password'), blank=True, default='')
    # Sent back by the editing page to detect concurrent changes; incremented on every save.
    version = models.PositiveIntegerField(default=1, editable=False)
    updated_at = models.DateTimeField(auto_now=True)

    class Meta:
        abstract = True

    def __str__(self):
        return str(self._meta.verbose_name)

    @property
    def password_set(self):
        return bool(self.password)

    @classmethod
    def current(cls):
        """The single row, or None when none has been saved yet."""
        return cls.objects.filter(pk=cls.SINGLETON_PK).first()


class PlatformMailSettings(MailServerFields):
    """The platform's default mail server, used by stores without their own. Public schema only (apps.mail is a
    shared app); store schemas reach it through the search path. Only platform superusers edit it."""
    default_from_email = models.EmailField(_('Default From address'), blank=True)

    class Meta:
        verbose_name = _('Mail server')
        verbose_name_plural = _('Mail server')
        constraints = [models.CheckConstraint(condition=Q(pk=1), name='mail_platform_singleton')]
