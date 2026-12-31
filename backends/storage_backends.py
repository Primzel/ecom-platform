import logging
import time

from django.contrib.staticfiles.storage import ManifestFilesMixin
from django.core.exceptions import ImproperlyConfigured
from django.db import connection
from django_tenants.staticfiles.storage import TenantStaticFilesStorage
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


class TenantManifestStaticFilesStorage(ManifestFilesMixin, TenantStaticFilesStorage):
    """Collected static files on the local filesystem, one folder per schema, with content-hashed names
    (`store-settings.3f9a1c0b2d4e.js`). A changed file gets a new URL, so nginx and a CDN in front of it can cache
    `/static/` for a year without ever serving an old copy after a deploy.

    Django's manifest storage reads one `staticfiles.json` when it is built. This storage is shared by every store, so
    the manifest is read and cached per schema, from that schema's own folder: one store's manifest never names
    another store's files.
    """
    manifest_strict = False
    # A store whose files were not collected yet (a new store before the next deploy) has no manifest. Read it again
    # after this many seconds rather than on every {% static %}.
    missing_manifest_retry = 60

    def __init__(self, *args, **kwargs):
        self._manifests = {}
        super().__init__(*args, **kwargs)
        # The parents' __init__ loaded the manifest of whichever schema was active at startup; load lazily instead.
        self._manifests = {}

    def _manifest_entry(self):
        schema = connection.schema_name
        entry = self._manifests.get(schema)
        if entry is None or (entry['retry_at'] is not None and time.monotonic() >= entry['retry_at']):
            paths, manifest_hash = self.load_manifest()
            retry_at = None if paths else time.monotonic() + self.missing_manifest_retry
            entry = self._manifests[schema] = {'paths': paths, 'hash': manifest_hash, 'retry_at': retry_at}
        return entry

    # ManifestFilesMixin reads and writes these two attributes; route them to the current schema's entry.
    @property
    def hashed_files(self):
        return self._manifest_entry()['paths']

    @hashed_files.setter
    def hashed_files(self, value):
        self._manifests.setdefault(connection.schema_name, {'hash': '', 'retry_at': None}).update(
            paths=value, retry_at=None)

    @property
    def manifest_hash(self):
        return self._manifest_entry()['hash']

    @manifest_hash.setter
    def manifest_hash(self, value):
        self._manifests.setdefault(connection.schema_name, {'paths': {}, 'retry_at': None}).update(
            hash=value, retry_at=None)

    def stored_name(self, name):
        """A file that is neither in the manifest nor on disk keeps its plain name, so the page links to it and gets a
        404 for that one file, as it did before hashing, instead of failing the whole page with a ValueError."""
        try:
            return super().stored_name(name)
        except ValueError:
            log.warning('static file not found for schema %s: %s', connection.schema_name, name)
            return name
