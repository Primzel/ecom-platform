"""Reads and writes for the store's settings. Views stay thin; every rule lives here.

A store has at most one active Setting row (database constraint). This module only ever edits that row, and the
first save creates it. Every write sends the version the page last saw: a mismatch is a 409, so one staff user
never silently overwrites another's changes.
"""
import logging

from django import forms
from django.conf import settings as django_settings
from django.core.cache import cache
from django.core.exceptions import PermissionDenied, ValidationError
from django.core.mail import EmailMessage
from django.db import IntegrityError, connection, transaction
from django.utils.translation import gettext as _, gettext_lazy
from oscar.core.loading import get_model

from apps.dashboard.ajax import ActionError, ConflictError, InvalidData, form_errors
from apps.dashboard.settings.currency import currency_factor, is_available, store_currency
from apps.dashboard.settings.forms import EDITABLE_FIELDS, SettingDataForm
from apps.dashboard.settings.models import DEFAULT_LOGO_SIZE, Setting
from apps.mail.audit import audit as mail_audit
from apps.payment.models import PaymentMethod
from primzel.payment_gateways.currencies import gateway_supports

Basket = get_model('basket', 'Basket')
Line = get_model('basket', 'Line')
StockRecord = get_model('partner', 'StockRecord')

logger = logging.getLogger(__name__)
audit_logger = logging.getLogger('primzel.audit')

MAX_LOGO_BYTES = 2 * 1024 * 1024
MAX_LOGO_SIDE = 4000  # pixels; a small file can still decode to hundreds of MB
LOGO_FORMATS = {'JPEG', 'PNG', 'WEBP'}
TEST_EMAIL_INTERVAL = 60  # seconds, per staff user


class StaleSettingsError(ConflictError):
    message = gettext_lazy('These settings were changed by someone else. Reload to see them; '
                           'your changes have not been saved.')


class RateLimited(Exception):
    """A second test email within TEST_EMAIL_INTERVAL. Returned as 429."""


def audit(action, user, fields=()):
    # Field names and ids only: never values, email addresses, phone numbers or file names.
    audit_logger.info('settings_audit action=%s fields=%s user_id=%s schema=%s', action,
                      ','.join(sorted(fields)) or '-', getattr(user, 'pk', None), connection.schema_name)


def _require_staff(user):
    """Data-layer authorisation, in addition to the views': allow active staff only, deny everything else."""
    if user is None or not (user.is_authenticated and user.is_active and user.is_staff):
        raise PermissionDenied


def _require_superuser(user, action):
    """Changing the currency relabels every price and payment method in the store: store administrators only.
    Refusals are logged."""
    if user is None or not (user.is_authenticated and user.is_active and user.is_staff and user.is_superuser):
        audit_logger.warning('settings_audit action=%s outcome=denied user_id=%s schema=%s', action,
                             getattr(user, 'pk', None), connection.schema_name)
        raise PermissionDenied


def serialize(setting):
    """What the settings page shows. `version` is None until the store's settings are first saved."""
    if setting is None:
        return {'version': None, 'store_name': '', 'tagline': '', 'logo_url': None,
                'logo_size': DEFAULT_LOGO_SIZE, 'store_from_email': '', 'store_phone_number': '',
                'currency': store_currency()}
    return {
        'version': setting.version,
        'store_name': setting.store_name,
        'tagline': setting.tagline or '',
        'logo_url': setting.logo.url if setting.logo else None,
        'logo_size': setting.logo_size,
        'store_from_email': setting.store_from_email or '',
        'store_phone_number': setting.store_phone_number or '',
        'currency': setting.currency,
    }


def get_store_from_email(default=None):
    """The sender for customer emails: the saved address, or `default` when there is none."""
    setting = Setting.current()
    if setting is not None and setting.store_from_email:
        return setting.store_from_email
    return default


def _lock_current(version):
    setting = Setting.objects.select_for_update().filter(is_active=True).first()
    if setting is None or version is None or version != setting.version:
        raise StaleSettingsError()
    return setting


def _changes(data):
    """The editable fields present in `data`. Values must be text; null means empty."""
    changes, errors = {}, {}
    for name in EDITABLE_FIELDS:
        if name not in data:
            continue
        value = '' if data[name] is None else data[name]
        if not isinstance(value, str):
            errors[name] = [_('Enter text.')]
        changes[name] = value
    if errors:
        raise InvalidData(errors)
    return changes


def save_settings(data, user):
    """Create the store's settings (when data['version'] is None) or update them. Only the fields present in
    `data` change. Returns the saved Setting."""
    _require_staff(user)
    changes = _changes(data)
    version = data.get('version')
    with transaction.atomic():
        if version is None:
            if Setting.objects.filter(is_active=True).exists():
                raise StaleSettingsError()
            setting, action = Setting(is_active=True), 'created'
        else:
            setting, action = _lock_current(version), 'updated'
        current = {name: getattr(setting, name) or '' for name in EDITABLE_FIELDS}
        form = SettingDataForm({**current, **changes}, instance=setting)
        if not form.is_valid():
            raise InvalidData(form_errors(form))
        changed = form.changed_data
        if action == 'updated' and not changed:
            return setting
        try:
            with transaction.atomic():
                setting = form.save()
        except IntegrityError:
            # Another staff user created the store's settings at the same moment.
            raise StaleSettingsError()
    audit(action, user, changed)
    return setting


def _check_logo(image):
    if image.size > MAX_LOGO_BYTES:
        raise InvalidData({'logo': [_('Logos must be 2 MB or smaller.')]})
    try:
        checked = forms.ImageField().clean(image)  # Pillow check; rewinds the file afterwards
    except ValidationError as error:
        raise InvalidData({'logo': error.messages})
    if getattr(getattr(checked, 'image', None), 'format', None) not in LOGO_FORMATS:
        raise InvalidData({'logo': [_('Use a JPEG, PNG or WebP image.')]})
    width, height = checked.image.size  # read from the header; pixels are not decoded
    if width > MAX_LOGO_SIDE or height > MAX_LOGO_SIDE:
        raise InvalidData({'logo': [_('Use an image no larger than 4000 x 4000 pixels.')]})


def set_logo(version, image, user):
    """Replace the logo with an upload, or remove it when `image` is None. Old files stay in storage
    (retention); only the reference changes."""
    _require_staff(user)
    if version is None:
        raise ActionError(_('Save the store name before adding a logo.'))
    if image is not None:
        _check_logo(image)  # before the row lock, so Pillow never runs while it is held
    with transaction.atomic():
        setting = _lock_current(version)
        if image is not None:
            setting.logo, action = image, 'logo_uploaded'
        else:
            setting.logo, action = None, 'logo_removed'
        setting.save(update_fields=['logo', 'updated_at'])
    audit(action, user, ['logo'])
    return setting


def send_test_email(user):
    """Send one fixed message to the staff user's own address, from the saved sender. At most one a minute per
    user. Returns the address it was sent to."""
    _require_staff(user)
    if not user.email:
        raise ActionError(_('Add an email address to your account first.'))
    setting = Setting.current()
    if setting is None:
        raise ActionError(_('Save your settings before sending a test email.'))
    key = 'store-settings:test-email:{}:{}'.format(connection.schema_name, user.pk)
    if not cache.add(key, True, TEST_EMAIL_INTERVAL):
        raise RateLimited()
    message = EmailMessage(
        subject=_('Test email from %(store)s') % {'store': setting.store_name},
        body=_('This is a test email from your store settings page. If you can read it, customer emails can '
               'be sent from this address.'),
        from_email=setting.store_from_email or getattr(django_settings, 'OSCAR_FROM_EMAIL', None),
        to=[user.email],
    )
    try:
        message.send()
    except Exception as error:  # any mail backend (SMTP, API, ...) can fail in its own way
        # The error type only: mail server messages can contain addresses.
        logger.warning('store settings test email failed: %s', type(error).__name__)
        mail_audit('test_failed', 'store', user, result=type(error).__name__)
        raise ActionError(_("Couldn't send the test email."))
    audit('test_email_sent', user)
    mail_audit('test_sent', 'store', user)
    return user.email


# Baskets a shopper can still change. Frozen baskets are mid-payment: they finish in the currency they started in.
RELABELLED_BASKET_STATUSES = (Basket.OPEN, Basket.SAVED)


def _check_currency(code):
    if not is_available(code):
        raise InvalidData({'currency': [_('Choose a currency from the list.')]})


def _currency_plan(code):
    """What a change to `code` touches in this store. Reads only."""
    methods = list(PaymentMethod.objects.select_related('payment_gateway').defer('secret_key', 'signing_secret_key')
                   .order_by('pk'))
    deactivated = [m for m in methods if m.is_active and not gateway_supports(m.payment_gateway.slug, code)]
    return {
        'stockrecords': StockRecord.objects.exclude(price_currency=code).count(),
        'basket_lines': Line.objects.filter(basket__status__in=RELABELLED_BASKET_STATUSES)
                                    .exclude(price_currency=code).count(),
        'methods': methods,
        'deactivated': deactivated,
    }


def preview_currency_change(code, user):
    """What changing the store currency to `code` would do, for the confirmation step. Changes nothing."""
    _require_superuser(user, 'currency_preview')
    _check_currency(code)
    plan = _currency_plan(code)
    return {
        'currency': code,
        'factor': currency_factor(code),
        'stockrecords': plan['stockrecords'],
        'basket_lines': plan['basket_lines'],
        'payment_methods': len(plan['methods']),
        'deactivated': [{'id': m.pk, 'title': m.title} for m in plan['deactivated']],
    }


def change_store_currency(code, version, user):
    """Relabel the store to `code`: amounts keep their numbers, only the currency changes. Prices, the lines of open
    and saved baskets, and payment methods (currency and minor-unit factor) all change in one transaction. Payment
    methods whose gateway can't charge in `code` are switched off. Orders and frozen baskets are never changed.
    Returns a summary of what changed."""
    _require_superuser(user, 'currency_change')
    _check_currency(code)
    if version is None:
        raise ActionError(_('Save the store name before changing the currency.'))
    factor = currency_factor(code)
    with transaction.atomic():
        setting = _lock_current(version)
        if setting.currency == code:
            return setting, None
        old = setting.currency
        stockrecords = StockRecord.objects.exclude(price_currency=code).update(price_currency=code)
        basket_lines = (Line.objects.filter(basket__status__in=RELABELLED_BASKET_STATUSES)
                        .exclude(price_currency=code).update(price_currency=code))
        deactivated = []
        # Lock only this store's rows, not the shared gateway rows they join. Keys are deferred: never decrypted.
        methods = list(PaymentMethod.objects.select_for_update(of=('self',)).select_related('payment_gateway')
                       .defer('secret_key', 'signing_secret_key').order_by('pk'))
        for method in methods:
            fields = ['price_currency', 'currency_factory']
            method.price_currency, method.currency_factory = code, factor
            if method.is_active and not gateway_supports(method.payment_gateway.slug, code):
                method.is_active = False
                fields.append('is_active')
                deactivated.append(method.pk)
            method.save(update_fields=fields)  # never rewrites the encrypted keys
        setting.currency = code
        setting.save(update_fields=['currency', 'updated_at'])
    summary = {'stockrecords': stockrecords, 'basket_lines': basket_lines, 'payment_methods': len(methods),
               'deactivated': deactivated}
    # Codes, counts and ids only: never prices or keys.
    audit_logger.info('settings_audit action=currency_changed from=%s to=%s stockrecords=%s basket_lines=%s '
                      'payment_methods=%s deactivated=%s user_id=%s schema=%s', old, code, stockrecords,
                      basket_lines, len(methods), ','.join(map(str, deactivated)) or '-', getattr(user, 'pk', None),
                      connection.schema_name)
    return setting, summary
