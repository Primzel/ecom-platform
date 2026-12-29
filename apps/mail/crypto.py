"""Encryption at rest for stored SMTP passwords.

Values are stored as 'enc:v1:<fernet token>'. Keys come from settings.MAIL_SECRET_KEYS (MultiFernet: the first key
encrypts, every key decrypts), separate from PAYMENT_SECRET_KEYS. There is no plain-text fallback: a missing or bad
key raises, and so does a stored value that is not encrypted. Error messages never include a key, a token or a secret.
"""
from cryptography.fernet import Fernet, InvalidToken, MultiFernet
from django.conf import settings
from django.core.exceptions import ImproperlyConfigured, ValidationError
from django.db import models
from django.views.decorators.debug import sensitive_variables

PREFIX = 'enc:v1:'


class MailKeysNotConfigured(ImproperlyConfigured):
    """MAIL_SECRET_KEYS is missing or invalid."""


class MailSecretDecryptionError(Exception):
    """A stored SMTP password could not be read. The message never contains the value."""


def get_fernet():
    keys = getattr(settings, 'MAIL_SECRET_KEYS', None) or []
    if not keys:
        raise MailKeysNotConfigured('MAIL_SECRET_KEYS is not set.')
    try:
        return MultiFernet([Fernet(key.encode('ascii') if isinstance(key, str) else key) for key in keys])
    except (ValueError, TypeError, UnicodeEncodeError):
        raise MailKeysNotConfigured('MAIL_SECRET_KEYS contains an invalid key.') from None


def is_encrypted(value):
    return isinstance(value, str) and value.startswith(PREFIX)


@sensitive_variables('value')
def encrypt(value):
    if value is None or value == '':
        return value
    return PREFIX + get_fernet().encrypt(str(value).encode('utf-8')).decode('ascii')


@sensitive_variables('value', 'fernet')
def decrypt(value):
    if value is None or value == '':
        return value
    if not is_encrypted(value):
        raise MailSecretDecryptionError('A stored mail password is not encrypted.')
    fernet = get_fernet()
    try:
        return fernet.decrypt(value[len(PREFIX):].encode('ascii')).decode('utf-8')
    except (InvalidToken, UnicodeError):
        raise MailSecretDecryptionError('A stored mail password cannot be decrypted with the configured keys.') \
            from None


class EncryptedTextField(models.TextField):
    """Encrypts on write, decrypts on read. Lookups on it never match (encryption is not deterministic)."""

    @sensitive_variables('value')
    def from_db_value(self, value, expression, connection):
        return decrypt(value)

    @sensitive_variables('value')
    def to_python(self, value):
        if is_encrypted(value):
            try:
                return decrypt(value)
            except MailSecretDecryptionError:
                raise ValidationError('This value cannot be decrypted with the configured keys.') from None
        return super().to_python(value)

    @sensitive_variables('value')
    def get_prep_value(self, value):
        return encrypt(super().get_prep_value(value))

    def value_to_string(self, obj):
        """Serialization (dumpdata) never writes cleartext: it writes a fresh token under the current first key."""
        return encrypt(self.value_from_object(obj))
