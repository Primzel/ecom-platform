"""Private quarantine for uploaded store-theme packages. Layout: <root>/<tenant_id>/<uuid hex>.zip.

Packages here are untrusted and are never served: not by nginx, Django or the CDN. A Celery task validates, scans and
signs them, then deletes them. Backends: file:// and s3://, chosen by THEME_QUARANTINE (a location that differs from
THEME_STORE; see check themes.E002). Keys are validated by `tenant_of` before any storage access, so a crafted key can't
traverse. Messages never include keys, filenames or contents.
"""
import os
import re
import stat
import tempfile
import time
import uuid
from pathlib import Path
from urllib.parse import urlparse

from django.conf import settings
from django.core.exceptions import ImproperlyConfigured

from apps.themes.errors import PackageInvalid, ThemeUnavailable

KEY_RE = re.compile(r'^([1-9][0-9]*)/([0-9a-f]{32})\.zip$')
TEMP_RE = re.compile(r'^([1-9][0-9]*)/(\.tmp-[A-Za-z0-9_]+)$')
CHUNK = 64 * 1024
SPOOL_MEMORY_BYTES = 4 * 1024 * 1024


def tenant_of(key):
    """The tenant id in a quarantine key. Anything but `<positive int>/<32 hex>.zip` is PackageInvalid."""
    match = KEY_RE.fullmatch(key) if isinstance(key, str) else None
    if not match:
        raise PackageInvalid('Not a valid quarantine key.')
    return int(match.group(1))


def new_key(tenant_id):
    if not isinstance(tenant_id, int) or isinstance(tenant_id, bool) or tenant_id < 1:
        raise PackageInvalid('The tenant id must be a positive integer.')
    return f'{tenant_id}/{uuid.uuid4().hex}.zip'


def too_large(max_bytes):
    return PackageInvalid(f'The package is larger than {max_bytes // (1024 * 1024)} MB.')


def read_chunks(stream, max_bytes):
    """Yield 64 KiB chunks from anything with .read(); raise as soon as the total passes max_bytes."""
    total = 0
    while True:
        chunk = stream.read(CHUNK)
        if not chunk:
            return
        total += len(chunk)
        if total > max_bytes:
            raise too_large(max_bytes)
        yield chunk


class FileSystemQuarantine:
    def __init__(self, root):
        self.root = Path(root)

    def _prepare_root(self):
        self.root.mkdir(mode=0o700, parents=True, exist_ok=True)

    def _path(self, key):
        tenant_of(key)
        root = self.root.resolve()
        path = (root / key).resolve()
        if root not in path.parents:
            raise PackageInvalid('Not a valid quarantine key.')
        return path

    def put(self, tenant_id, data_stream, max_bytes):
        key = new_key(tenant_id)
        self._prepare_root()
        folder = self.root / str(tenant_id)
        try:
            folder.mkdir(mode=0o700, exist_ok=True)
            info = os.lstat(folder)
            if not stat.S_ISDIR(info.st_mode) or folder.resolve().parent != self.root.resolve():
                raise PackageInvalid('The quarantine folder is not a plain directory.')
            os.chmod(folder, 0o700)
        except OSError as error:
            raise ThemeUnavailable('Could not prepare the quarantine.') from error
        fd, temp = tempfile.mkstemp(prefix='.tmp-', dir=folder)
        try:
            with os.fdopen(fd, 'wb') as out:
                os.fchmod(out.fileno(), 0o600)
                for chunk in read_chunks(data_stream, max_bytes):
                    out.write(chunk)
            os.rename(temp, self._path(key))
        except BaseException:
            try:
                os.unlink(temp)
            except FileNotFoundError:
                pass
            raise
        return key

    def get(self, key):
        path = self._path(key)
        try:
            return path.read_bytes()
        except FileNotFoundError:
            raise PackageInvalid('The package is no longer in quarantine.') from None

    def delete(self, key):
        try:
            self._path(key).unlink()
        except FileNotFoundError:
            pass

    def delete_temp(self, name):
        """Remove one orphaned `.tmp-*` file as listed by stale_temp_files. Anything else is PackageInvalid."""
        if not isinstance(name, str) or not TEMP_RE.fullmatch(name):
            raise PackageInvalid('Not a valid quarantine temp file.')
        root = self.root.resolve()
        path = self.root / name
        if path.is_symlink() or root not in path.resolve().parents:
            raise PackageInvalid('Not a valid quarantine temp file.')
        try:
            path.unlink()
        except FileNotFoundError:
            pass

    @staticmethod
    def _older(path, cutoff):
        try:
            return path.is_file() and not path.is_symlink() and path.stat().st_mtime <= cutoff
        except FileNotFoundError:  # deleted by another worker meanwhile
            return False

    def stale_temp_files(self, hours):
        """Orphaned `.tmp-*` upload files (a crashed worker) older than `hours`, as `<tenant>/<name>`, for cleanup."""
        cutoff = time.time() - hours * 3600
        found = []
        if not self.root.is_dir():
            return found
        for folder in self.root.iterdir():
            if folder.is_dir() and not folder.is_symlink() and folder.name.isdigit():
                found += [f'{folder.name}/{p.name}' for p in folder.glob('.tmp-*') if self._older(p, cutoff)]
        return sorted(found)

    def older_than(self, hours):
        cutoff = time.time() - hours * 3600
        found = []
        if not self.root.is_dir():
            return found
        for folder in self.root.iterdir():
            if not folder.is_dir() or folder.is_symlink() or not folder.name.isdigit():
                continue
            for path in folder.iterdir():
                key = f'{folder.name}/{path.name}'
                if KEY_RE.fullmatch(key) and self._older(path, cutoff):
                    found.append(key)
        return sorted(found)


    def keys_for_tenant(self, tenant_id):
        """Every quarantined package and temp file of one store (offboarding: `theme purge_store`)."""
        folder = self.root / str(int(tenant_id))
        if not folder.is_dir() or folder.is_symlink():
            return []
        return sorted(f'{folder.name}/{p.name}' for p in folder.iterdir()
                      if KEY_RE.fullmatch(f'{folder.name}/{p.name}') or TEMP_RE.fullmatch(f'{folder.name}/{p.name}'))


class S3Quarantine:
    """Credentials come from boto3's default chain. Objects are encrypted at rest (SSE-S3)."""

    def __init__(self, bucket, prefix='', endpoint_url=None):
        import boto3
        self.bucket = bucket
        self.prefix = prefix.strip('/')
        self.client = boto3.client('s3', endpoint_url=endpoint_url)

    def _key(self, key):
        tenant_of(key)
        return '/'.join(part for part in (self.prefix, key) if part)

    def put(self, tenant_id, data_stream, max_bytes):
        from botocore.exceptions import BotoCoreError, ClientError
        key = new_key(tenant_id)
        # Buffer (memory up to a few MiB, then disk); upload only once the size check has passed.
        with tempfile.SpooledTemporaryFile(max_size=SPOOL_MEMORY_BYTES) as buffer:
            for chunk in read_chunks(data_stream, max_bytes):
                buffer.write(chunk)
            buffer.seek(0)
            try:
                self.client.upload_fileobj(buffer, self.bucket, self._key(key), ExtraArgs={
                    'ServerSideEncryption': 'AES256', 'ContentType': 'application/zip'})
            except (ClientError, BotoCoreError) as error:
                raise ThemeUnavailable('Could not write to the quarantine.') from error
        return key

    def get(self, key):
        from botocore.exceptions import BotoCoreError, ClientError
        try:
            response = self.client.get_object(Bucket=self.bucket, Key=self._key(key))
            # Cap = the larger of the upload limit (what the scanner accepts) and the unpacked limit, so a legitimate
            # upload is never refused; the read is bounded whatever ContentLength says.
            cap = max(settings.THEME_CLAMD_STREAM_MAX_BYTES, settings.THEME_MAX_UNPACKED_BYTES)
            if response.get('ContentLength', 0) > cap:
                response['Body'].close()
                raise PackageInvalid('The package is too large to read.')
            data = response['Body'].read(cap + 1)
            if len(data) > cap:
                raise PackageInvalid('The package is too large to read.')
            return data
        except ClientError as error:
            if error.response.get('Error', {}).get('Code') in ('404', 'NoSuchKey', 'NotFound'):
                raise PackageInvalid('The package is no longer in quarantine.') from None
            raise ThemeUnavailable('Could not read from the quarantine.') from error
        except BotoCoreError as error:
            raise ThemeUnavailable('Could not read from the quarantine.') from error

    def delete(self, key):
        from botocore.exceptions import BotoCoreError, ClientError
        try:
            self.client.delete_object(Bucket=self.bucket, Key=self._key(key))
        except (ClientError, BotoCoreError) as error:
            raise ThemeUnavailable('Could not delete from the quarantine.') from error

    def older_than(self, hours):
        from botocore.exceptions import BotoCoreError, ClientError
        from datetime import datetime, timedelta, timezone
        cutoff = datetime.now(timezone.utc) - timedelta(hours=hours)
        base = f'{self.prefix}/' if self.prefix else ''
        found = []
        try:
            for page in self.client.get_paginator('list_objects_v2').paginate(Bucket=self.bucket, Prefix=base):
                for item in page.get('Contents', []):
                    key = item['Key'][len(base):]
                    if KEY_RE.fullmatch(key) and item['LastModified'] <= cutoff:
                        found.append(key)
        except (ClientError, BotoCoreError) as error:
            raise ThemeUnavailable('Could not list the quarantine.') from error
        return sorted(found)

    def keys_for_tenant(self, tenant_id):
        """Every quarantined package of one store (offboarding: `theme purge_store`)."""
        from botocore.exceptions import BotoCoreError, ClientError
        base = f'{self.prefix}/' if self.prefix else ''
        prefix = f'{base}{int(tenant_id)}/'
        found = []
        try:
            for page in self.client.get_paginator('list_objects_v2').paginate(Bucket=self.bucket, Prefix=prefix):
                found += [item['Key'][len(base):] for item in page.get('Contents', [])
                          if KEY_RE.fullmatch(item['Key'][len(base):])]
        except (ClientError, BotoCoreError) as error:
            raise ThemeUnavailable('Could not list the quarantine.') from error
        return sorted(found)


def get_quarantine(url=None):
    from apps.themes.store import parse_s3_url
    url = url or settings.THEME_QUARANTINE
    parsed = urlparse(url)
    if parsed.scheme == 'file':
        if not parsed.path:
            raise ImproperlyConfigured('A file:// quarantine needs an absolute path.')
        return FileSystemQuarantine(parsed.path)
    if parsed.scheme == 's3':
        return S3Quarantine(*parse_s3_url(parsed))
    raise ImproperlyConfigured('THEME_QUARANTINE must be a file:// or s3:// URL.')
