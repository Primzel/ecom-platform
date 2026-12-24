"""Theme stores: where signed packages are published. Layout: <root>/<name>/<version>/package.zip(.sig).

A published version is immutable. Backends: file:// (a VPS disk, a mounted volume, AWS EFS, an air-gapped install)
and s3:// (AWS S3, MinIO, LocalStack, R2, GCS in S3 mode). Only this package knows about storage.
"""
from typing import Protocol
from urllib.parse import parse_qs, urlparse

from django.conf import settings
from django.core.exceptions import ImproperlyConfigured

PACKAGE = 'package.zip'
SIGNATURE = 'package.zip.sig'


class ThemeStore(Protocol):
    def put(self, name: str, version: str, package: bytes, signature: bytes) -> None: ...

    def get(self, name: str, version: str) -> tuple[bytes, bytes]: ...

    def exists(self, name: str, version: str) -> bool: ...

    def delete(self, name: str, version: str) -> None: ...

    def versions(self, name: str) -> list[str]: ...


def parse_s3_url(parsed):
    """s3://bucket/prefix?endpoint=http://host:port -> (bucket, prefix, endpoint or None)."""
    bucket = parsed.netloc
    if not bucket:
        raise ImproperlyConfigured('An s3:// URL needs a bucket: s3://bucket/prefix.')
    endpoint = (parse_qs(parsed.query).get('endpoint') or [None])[0]
    if endpoint and urlparse(endpoint).scheme not in ('http', 'https'):
        raise ImproperlyConfigured('The s3 endpoint must be an http:// or https:// URL.')
    return bucket, parsed.path.strip('/'), endpoint


def get_store(url=None):
    url = url or settings.THEME_STORE
    parsed = urlparse(url)
    if parsed.scheme == 'file':
        from apps.themes.store.filesystem import FileSystemStore
        if not parsed.path:
            raise ImproperlyConfigured('A file:// theme store needs an absolute path: file:///srv/themes.')
        return FileSystemStore(parsed.path)
    if parsed.scheme == 's3':
        from apps.themes.store.s3 import S3Store
        return S3Store(*parse_s3_url(parsed))
    raise ImproperlyConfigured('THEME_STORE must be a file:// or s3:// URL.')
