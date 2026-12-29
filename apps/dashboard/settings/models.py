import os
import re
import uuid

from django.core.exceptions import ValidationError
from django.core.validators import RegexValidator
from django.db import connection, models
from django.db.models import Q
from django.utils.translation import gettext_lazy as _
from oscar.core.utils import get_default_currency

from apps.dashboard.settings.currency import validate_currency

from apps.mail.models import MailServerFields

LOGO_EXTENSIONS = {'.jpg', '.jpeg', '.png', '.webp'}
LOGO_SIZE_MIN, LOGO_SIZE_MAX = 16, 600
DEFAULT_LOGO_SIZE = '100x100'
# ASCII digits only (\d would accept other scripts). Used with fullmatch, so a trailing newline can't get through.
LOGO_SIZE_PATTERN = re.compile(r'([0-9]{2,3})x([0-9]{2,3})')


def get_tenant_specific_upload_folder(instance, filename):
    """Old upload path. Kept only because migrations 0001 and 0004 refer to it."""
    return 'logo/{0}/{1}'.format(connection.tenant.name, filename)


def logo_upload_to(instance, filename):
    """logo/<schema>/<random>.<ext>: per-store folder, no collisions, no original file names."""
    extension = os.path.splitext(filename)[1].lower()
    if extension not in LOGO_EXTENSIONS:
        extension = ''
    return 'logo/{}/{}{}'.format(connection.schema_name, uuid.uuid4().hex, extension)


def parse_logo_size(value):
    """'<width>x<height>' -> (width, height) when both are within bounds, otherwise None."""
    match = LOGO_SIZE_PATTERN.fullmatch(value or '')
    if match is None:
        return None
    width, height = int(match.group(1)), int(match.group(2))
    if not all(LOGO_SIZE_MIN <= side <= LOGO_SIZE_MAX for side in (width, height)):
        return None
    return width, height


def validate_logo_size(value):
    """The value is passed to the thumbnail library as a geometry, so only plain sizes get through."""
    if parse_logo_size(value) is None:
        raise ValidationError(_('Enter a size such as 100x100, each side from 16 to 600 pixels.'), code='invalid')


# \Z, not $: $ would let a trailing newline through. The value goes into tel: links.
validate_phone = RegexValidator(r'^[0-9+() .\-]*\Z', _('Use digits, spaces and + ( ) - . only.'))


class EffectiveSettingManager(models.Manager):
    """The store's settings: the active row. A database constraint allows at most one."""

    def get_queryset(self):
        return super().get_queryset().filter(is_active=True).order_by('-id')

    def get(self):
        return self.get_queryset().first()


class Setting(models.Model):
    store_name = models.CharField(max_length=255, verbose_name=_('Store Name'),
                                  help_text=_('Please add store name not more then 255 characters.'))
    tagline = models.CharField(max_length=255, verbose_name=_('Tagline'),
                               help_text=_('Please add store tagline not more then 255 characters.'), default=None,
                               blank=True, null=True)
    logo = models.ImageField(upload_to=logo_upload_to, verbose_name=_('Store Logo'), blank=True, max_length=255)
    logo_size = models.CharField(max_length=255, verbose_name=_('Logo size (width × height)'),
                                 default=DEFAULT_LOGO_SIZE, validators=[validate_logo_size],
                                 help_text=_('In pixels, for example 100x100.'))
    store_from_email = models.EmailField(
        verbose_name=_('From e-mail address.'), null=True, blank=True,
        help_text=_('Please enter email address from you want to send email messages to your customers.')
    )
    store_phone_number = models.CharField(max_length=50, verbose_name=_('Store support contact number.'), null=True,
                                          blank=True, validators=[validate_phone],
                                          help_text=_("Shown in the storefront's top bar."))
    # Changed only through services.change_store_currency, which relabels the store's prices and payment methods.
    currency = models.CharField(max_length=3, verbose_name=_('Store currency'), default=get_default_currency,
                                validators=[validate_currency])
    is_active = models.BooleanField(default=False)
    updated_at = models.DateTimeField(auto_now=True)

    # `objects` first, so it is the default manager: the admin and migrations see every row.
    objects = models.Manager()
    effective_settings = EffectiveSettingManager()

    class Meta:
        constraints = [
            models.UniqueConstraint(fields=['is_active'], condition=Q(is_active=True), name='one_active_setting'),
        ]

    def __str__(self):
        return self.store_name

    @property
    def version(self):
        """Opaque token the settings page sends back to detect concurrent changes."""
        return self.updated_at.isoformat()

    @classmethod
    def current(cls):
        """The store's settings, or None when none have been saved yet."""
        return cls.effective_settings.get()


class FooterSettings(models.Model):
    """What the storefront footer shows apart from its links (those come from the footer menu). One row per
    store (pk 1). Values are checked by apps.dashboard.settings.footer before they are saved."""
    SINGLETON_PK = 1

    show_account_links = models.BooleanField(_('Show account links'), default=True)
    features = models.JSONField(_('Promise boxes'), default=list, blank=True)
    social_links = models.JSONField(_('Social links'), default=dict, blank=True)
    show_contact = models.BooleanField(_('Show contact details'), default=False)
    show_payment_methods = models.BooleanField(_('Show payment methods'), default=True)
    copyright_text = models.CharField(_('Copyright text'), max_length=200, blank=True)
    updated_at = models.DateTimeField(auto_now=True)

    class Meta:
        constraints = [models.CheckConstraint(condition=Q(pk=1), name='settings_footer_singleton')]

    def __str__(self):
        return 'Footer settings'

    @property
    def version(self):
        """Opaque token the footer page sends back to detect concurrent changes."""
        return self.updated_at.isoformat()

    @classmethod
    def current(cls):
        """The store's footer settings, or None when none have been saved yet."""
        return cls.objects.filter(pk=cls.SINGLETON_PK).first()


class StoreMailSettings(MailServerFields):
    """The store's own outgoing mail server (one row, pk 1). When enabled it replaces the platform default for this
    store's email. Checked strictly (public addresses, mail ports, TLS) on save and at every connection. The From
    address stays in Setting.store_from_email."""

    class Meta:
        verbose_name = _('Store mail server')
        verbose_name_plural = _('Store mail server')
        constraints = [models.CheckConstraint(condition=Q(pk=1), name='settings_mail_singleton')]
        permissions = [('change_mail_server', _('Can change the store mail server'))]
