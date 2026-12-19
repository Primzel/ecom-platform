"""Encryption at rest for payment gateway secrets.

Values are stored as 'enc:v1:<fernet token>'. Keys come from settings.PAYMENT_SECRET_KEYS (MultiFernet: the first
key encrypts, every key decrypts). There is no plain-text fallback: a missing or bad key raises, and so does a stored
value that is not encrypted. Error messages never include a key, a token or a secret.
"""
from cryptography.fernet import Fernet, InvalidToken, MultiFernet
from django.conf import settings
from django.core import checks
from django.core.exceptions import ImproperlyConfigured
from django.db import models

PREFIX = 'enc:v1:'


class SecretDecryptionError(Exception):
    """A stored payment secret could not be read. The message never contains the value."""


def get_fernet():
    keys = getattr(settings, 'PAYMENT_SECRET_KEYS', None) or []
    if not keys:
        raise ImproperlyConfigured('PAYMENT_SECRET_KEYS is not set.')
    try:
        return MultiFernet([Fernet(key.encode('ascii') if isinstance(key, str) else key) for key in keys])
    except (ValueError, TypeError, UnicodeEncodeError):
        raise ImproperlyConfigured('PAYMENT_SECRET_KEYS contains an invalid key.') from None


def is_encrypted(value):
    return isinstance(value, str) and value.startswith(PREFIX)


def encrypt(value):
    if value is None or value == '':
        return value
    return PREFIX + get_fernet().encrypt(str(value).encode('utf-8')).decode('ascii')


def decrypt(value):
    if value is None or value == '':
        return value
    if not is_encrypted(value):
        raise SecretDecryptionError('A stored payment secret is not encrypted.')
    fernet = get_fernet()
    try:
        return fernet.decrypt(value[len(PREFIX):].encode('ascii')).decode('utf-8')
    except (InvalidToken, UnicodeError):
        raise SecretDecryptionError('A stored payment secret cannot be decrypted with the configured keys.') from None


class EncryptedTextField(models.TextField):
    """Encrypts on write, decrypts on read. Lookups on it never match (encryption is not deterministic)."""

    def from_db_value(self, value, expression, connection):
        return decrypt(value)

    def get_prep_value(self, value):
        return encrypt(super().get_prep_value(value))


def check_payment_secret_keys(app_configs, **kwargs):
    try:
        get_fernet()
    except ImproperlyConfigured as exc:
        return [checks.Error(str(exc), id='payment.E001',
                             hint='Set PAYMENT_SECRET_KEYS to a comma-separated list of Fernet keys.')]
    return []
