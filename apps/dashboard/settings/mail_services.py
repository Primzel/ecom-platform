"""The store's own outgoing mail server: reads and writes. Every rule lives here; views stay thin.

Access: active store superusers, or active staff holding settings.change_mail_server. Plain staff are refused.
Checked here as well as in the views (deny by default).

Passwords are write-only: serialize_mail returns `password_set`, never the value. A blank or missing password keeps
the stored one; `clear_password: true` removes it. When the server is enabled the strict outbound checks run on
save (mail ports, TLS, host syntax, public addresses only); apps.mail.backends runs them again at every connection.
Audit lines name changed fields only.
"""
import contextlib

from django.core.exceptions import PermissionDenied
from django.db import IntegrityError, transaction
from django.utils.translation import gettext as _

from apps.dashboard.ajax import ActionError, InvalidData
from apps.dashboard.settings.models import StoreMailSettings
from apps.dashboard.settings.services import StaleSettingsError
from apps.mail.audit import audit
from apps.mail.crypto import MailKeysNotConfigured, MailSecretDecryptionError
from apps.mail.guards import MailHostRefused, check_static, resolve_addresses
from apps.mail.messages import refusal_error

PERMISSION = 'settings.change_mail_server'
FIELDS = ('enabled', 'host', 'port', 'security', 'username')
MAX_PASSWORD = 1024
SECURITY_VALUES = {value for value, _label in StoreMailSettings.SECURITY_CHOICES}


def can_manage_mail(user):
    if user is None or not (user.is_authenticated and user.is_active):
        return False
    return bool(user.is_superuser or (user.is_staff and user.has_perm(PERMISSION)))


def _require_manager(user):
    if not can_manage_mail(user):
        raise PermissionDenied


def serialize_mail(row):
    """What the settings page shows. Never the password. `version` is None until the first save."""
    if row is None:
        row = StoreMailSettings()
        version = None
    else:
        version = row.version
    return {'version': version, 'enabled': row.enabled, 'host': row.host, 'port': row.port,
            'security': row.security, 'username': row.username, 'password_set': row.password_set}


@contextlib.contextmanager
def _readable_passwords():
    """MAIL_SECRET_KEYS missing or wrong (system check mail.W001) is the operator's problem: tell the store so, as a
    plain error, instead of failing the request."""
    try:
        yield
    except (MailKeysNotConfigured, MailSecretDecryptionError) as error:
        audit('refused', 'store', None, result=type(error).__name__)
        raise ActionError(_("The mail server settings can't be read or saved right now. Ask the platform operator "
                            'to check the mail encryption keys.')) from None


def load_mail_settings(user):
    _require_manager(user)
    with _readable_passwords():
        return serialize_mail(StoreMailSettings.current())


def _clean(data, row):
    """The new values, merged over the current row: {field: value}, plus the new password or None to keep it, and
    whether to clear it. Raises InvalidData with per-field messages that never echo the input."""
    values, errors = {name: getattr(row, name) for name in FIELDS}, {}
    if 'enabled' in data:
        if isinstance(data['enabled'], bool):
            values['enabled'] = data['enabled']
        else:
            errors['enabled'] = [_('Choose on or off.')]
    for name, limit in (('host', 253), ('username', 254)):
        if name not in data:
            continue
        value = '' if data[name] is None else data[name]
        if not isinstance(value, str):
            errors[name] = [_('Enter text.')]
        elif len(value.strip()) > limit:
            errors[name] = [_('Use %(limit)d characters or fewer.') % {'limit': limit}]
        else:
            values[name] = value.strip()
    if 'port' in data:
        value = data['port']
        if isinstance(value, bool) or not isinstance(value, int) or not 1 <= value <= 65535:
            errors['port'] = [_('Enter a port number.')]
        else:
            values['port'] = value
    if 'security' in data:
        if data['security'] in SECURITY_VALUES:
            values['security'] = data['security']
        else:
            errors['security'] = [_('Choose STARTTLS or SSL/TLS.')]
    password = data.get('password')
    if password is not None and (not isinstance(password, str) or len(password) > MAX_PASSWORD):
        errors['password'] = [_('Enter a valid password.')]
    clear = data.get('clear_password', False)
    if not isinstance(clear, bool):
        errors['clear_password'] = [_('Choose on or off.')]
    if errors:
        raise InvalidData(errors)
    return values, (password or None), clear


def _check_server(values):
    """The strict checks, for an enabled server. The messages name the problem, never the host."""
    try:
        check_static(values['host'], values['port'], values['security'])
        resolve_addresses(values['host'], values['port'], public_only=True)
    except MailHostRefused as refusal:
        field, message = refusal_error(refusal.reason)
        raise InvalidData({field: [message]}) from None


def _lock(version):
    row = StoreMailSettings.objects.select_for_update().filter(pk=StoreMailSettings.SINGLETON_PK).first()
    if row is None or isinstance(version, bool) or version != row.version:
        raise StaleSettingsError()
    return row


def save_mail_settings(data, user):
    """Create the store's mail settings (data['version'] is None) or update them. Returns the saved row."""
    _require_manager(user)
    with _readable_passwords():
        return _save(data, user)


def _save(data, user):
    version = data.get('version')
    current = StoreMailSettings.current()
    if (current is None) != (version is None):
        raise StaleSettingsError()
    values, password, clear = _clean(data, current or StoreMailSettings())
    if values['enabled']:
        _check_server(values)  # DNS before the row lock, so a slow resolver never holds it
    with transaction.atomic():
        row = StoreMailSettings(pk=StoreMailSettings.SINGLETON_PK) if version is None else _lock(version)
        changed = [name for name in FIELDS if getattr(row, name) != values[name]]
        for name in changed:
            setattr(row, name, values[name])
        cleared = clear and row.password_set
        if cleared:
            row.password = ''
        elif password is not None and password != row.password:
            row.password = password
            changed.append('password')
        if version is not None and not changed and not cleared:
            return row
        if version is not None:
            row.version += 1
        try:
            with transaction.atomic():
                row.save(force_insert=version is None)
        except IntegrityError:
            raise StaleSettingsError()  # another user created the settings at the same moment
    if changed or version is None:
        audit('saved', 'store', user, changed)
    if cleared:
        audit('password_cleared', 'store', user, ['password'])
    return row
