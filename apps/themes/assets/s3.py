import mimetypes
from pathlib import Path

import boto3
from botocore.exceptions import ClientError

from apps.themes.assets import CACHE_CONTROL
from apps.themes.errors import ThemeUnavailable
from apps.themes.manifest import check_name_version

MARKER = '.published'


class S3AssetTarget:
    """An S3-compatible bucket behind a CDN. Files get long-lived cache headers; a marker object is written last, so
    a version is republished only if an earlier upload did not finish."""

    def __init__(self, bucket, prefix='', endpoint_url=None):
        self.bucket = bucket
        self.prefix = prefix.strip('/')
        self.client = boto3.client('s3', endpoint_url=endpoint_url)

    def _key(self, name, version, path):
        return '/'.join(part for part in (self.prefix, name, version, path) if part)

    def is_published(self, name, version):
        try:
            self.client.head_object(Bucket=self.bucket, Key=self._key(name, version, MARKER))
            return True
        except ClientError as error:
            if error.response.get('Error', {}).get('Code') in ('404', 'NoSuchKey', 'NotFound'):
                return False
            raise ThemeUnavailable('Could not reach the theme asset bucket.') from error

    def publish(self, name, version, static_dir):
        check_name_version(name, version)
        if self.is_published(name, version):
            return
        static_dir = Path(static_dir)
        files = sorted(p for p in static_dir.rglob('*') if p.is_file() and not p.is_symlink()) \
            if static_dir.is_dir() else []
        try:
            for path in files:
                content_type = mimetypes.guess_type(path.name)[0] or 'application/octet-stream'
                self.client.put_object(Bucket=self.bucket, Key=self._key(name, version, path.relative_to(static_dir).as_posix()),
                                       Body=path.read_bytes(), ContentType=content_type, CacheControl=CACHE_CONTROL)
            self.client.put_object(Bucket=self.bucket, Key=self._key(name, version, MARKER), Body=b'')
        except ClientError as error:
            raise ThemeUnavailable(f'Could not publish assets for {name}@{version}.') from error
