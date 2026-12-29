"""System check mail.W001: TenantMailBackend is in use, a stored SMTP password exists, and MAIL_SECRET_KEYS is
missing or invalid, so that password can't be read and mail through that server will fail."""
from django.conf import settings
from django.core import checks
from django.core.exceptions import ImproperlyConfigured
from django.db import DatabaseError
from django.db.models import TextField
from django.db.models.functions import Cast
from django_tenants.utils import get_public_schema_name, get_tenant_model, schema_context

BACKEND = 'apps.mail.backends.TenantMailBackend'


def _has_password(model):
    return model.objects.annotate(raw=Cast('password', TextField())).exclude(raw='').exclude(raw=None).exists()


def stored_password_exists():
    from apps.dashboard.settings.models import StoreMailSettings
    from apps.mail.models import PlatformMailSettings

    public = get_public_schema_name()
    with schema_context(public):
        if _has_password(PlatformMailSettings):
            return True
        schemas = list(get_tenant_model().objects.exclude(schema_name=public).values_list('schema_name', flat=True))
    for schema in schemas:
        with schema_context(schema):
            if _has_password(StoreMailSettings):
                return True
    return False


def check_mail_secret_keys(app_configs, **kwargs):
    if getattr(settings, 'EMAIL_BACKEND', '') != BACKEND:
        return []
    from apps.mail.crypto import get_fernet
    try:
        get_fernet()
        return []
    except ImproperlyConfigured:
        pass
    try:
        if not stored_password_exists():
            return []
    except DatabaseError:
        return []  # no database yet (first install): nothing stored to read
    return [checks.Warning('MAIL_SECRET_KEYS is missing or invalid, but a stored mail server password exists.',
                           id='mail.W001',
                           hint='Set MAIL_SECRET_KEYS to the comma-separated Fernet keys the passwords were saved '
                                'with; mail through those servers fails until then.')]
