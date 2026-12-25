import logging

from django.contrib.staticfiles.storage import ManifestFilesMixin
from django.core.exceptions import ImproperlyConfigured
from django.db import connection
from storages.backends.s3boto3 import S3Boto3Storage
from storages.utils import setting

from multitenancy.models import Tenant

log = logging.getLogger('primzel.logger')


def store_segment(name):
    """The store's key prefix, which must be exactly one path segment. Store names are free text and stores can share a
    bucket: a name like `<other store>/static` would put this store's media under the other store's static folder,
    which the store-tier CSP allows as a script source (AC-4, SC-18). Refused, not rewritten: existing stores keep
    their keys."""
    if not name or '/' in name or '\\' in name or name in ('.', '..'):
        raise ImproperlyConfigured('The store name is not usable as a storage path segment.')
    return name


class MediaStorage(S3Boto3Storage):
    file_overwrite = False
    secure_urls = False
    tenants = {}

    def __init__(self, **settings):
        super().__init__(**settings)

    def get_default_settings(self):
        settings = super(MediaStorage, self).get_default_settings()
        settings.update({'bucket_name': self.tenant_bucket_name})
        return settings

    @property
    def tenant(self):
        tenant = self.tenants.get(connection.schema_name, None)
        try:
            if not tenant:
                self.tenants[connection.schema_name] = tenant = Tenant.objects.get(schema_name=connection.schema_name)
        except Exception as ex:
            log.exception('Unable to get tenant', ex)
        return tenant

    @property
    def tenant_bucket_name(self):
        bucket_name = self.tenant.s3_bucket_name if self.tenant else setting('AWS_STORAGE_BUCKET_NAME')
        return bucket_name

    @property
    def bucket(self):
        return self.connection.Bucket(self.tenant_bucket_name)

    @property
    def location(self):
        return store_segment(self.tenant.name)


class StaticFileStorage(ManifestFilesMixin, MediaStorage):
    """Collected static files, under `<store>/static/` in the store's bucket: apart from staff-uploaded media (at
    `<store>/`), so the store-tier CSP can allow this prefix as a script source without admitting media (SC-18).
    Only collectstatic writes here."""
    file_overwrite = True
    manifest_strict = False
    secure_urls = False

    @property
    def location(self):
        return '{}/static'.format(super().location)

    def get_default_settings(self):
        settings = super(StaticFileStorage, self).get_default_settings()
        return settings
