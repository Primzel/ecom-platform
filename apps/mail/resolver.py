"""Which mail server to use for the current connection.

Order: the store's own server (StoreMailSettings in the current store schema, when enabled), the platform default
(PlatformMailSettings in the public schema, when enabled), the server environment (EMAIL_HOST etc.), otherwise
MailNotConfigured. Resolved each time the mail backend opens a connection, so the current schema decides.
"""
from dataclasses import dataclass, field

from django.conf import settings
from django.db import connection
from django_tenants.utils import get_public_schema_name


class MailNotConfigured(Exception):
    """No mail server is configured for this store, the platform or the environment."""

    def __init__(self):
        super().__init__('No mail server is configured.')


@dataclass(frozen=True)
class MailConfig:
    scope: str  # 'store' | 'platform' | 'environment'
    host: str
    port: int
    security: str  # 'starttls' | 'ssl' | 'none' (environment only)
    username: str
    password: str = field(repr=False)
    from_email: str = ''  # '' leaves the message's From as it is
    public_only: bool = False  # every resolved address must be public (store servers)


def _store_config():
    if connection.schema_name == get_public_schema_name():
        return None
    from apps.dashboard.settings.models import StoreMailSettings
    row = StoreMailSettings.current()
    if row is None or not row.enabled:
        return None
    return MailConfig(scope='store', host=row.host, port=row.port, security=row.security, username=row.username,
                      password=row.password, public_only=True)


def _platform_config():
    from apps.mail.models import PlatformMailSettings
    row = PlatformMailSettings.current()
    if row is None or not row.enabled:
        return None
    return MailConfig(scope='platform', host=row.host, port=row.port, security=row.security, username=row.username,
                      password=row.password, from_email=row.default_from_email, public_only=False)


def _environment_config():
    host = getattr(settings, 'EMAIL_HOST', '') or ''
    # 'localhost' is Django's default: treated as "not configured", so mail never silently goes to localhost:25.
    if not host or host == 'localhost':
        return None
    if getattr(settings, 'EMAIL_USE_SSL', False):
        security = 'ssl'
    elif getattr(settings, 'EMAIL_USE_TLS', False):
        security = 'starttls'
    else:
        security = 'none'
    return MailConfig(scope='environment', host=host, port=int(settings.EMAIL_PORT), security=security,
                      username=settings.EMAIL_HOST_USER or '', password=settings.EMAIL_HOST_PASSWORD or '',
                      public_only=False)


def resolve_config():
    for lookup in (_store_config, _platform_config, _environment_config):
        config = lookup()
        if config is not None:
            return config
    raise MailNotConfigured()
