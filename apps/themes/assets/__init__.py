"""Where theme static files are published at install, and the URLs templates use for them.

Targets: "cache" (dev and test: Django serves files from the local cache), file:///path (nginx serves the folder)
and s3://bucket/prefix (a CDN serves the bucket). A published version is never changed, so it can be cached forever.
"""
import posixpath
from urllib.parse import quote, urlparse

from django.conf import settings
from django.core.exceptions import ImproperlyConfigured

from apps.themes.manifest import check_name_version

CACHE_CONTROL = 'public, max-age=31536000, immutable'


class CacheAssetTarget:
    """Nothing to publish: the dev asset view serves files straight from the local cache."""

    def publish(self, name, version, static_dir):
        check_name_version(name, version)


def get_asset_target(url=None):
    url = url or settings.THEME_ASSET_TARGET
    if url == 'cache':
        return CacheAssetTarget()
    parsed = urlparse(url)
    if parsed.scheme == 'file' and parsed.path:
        from apps.themes.assets.filesystem import FileSystemAssetTarget
        return FileSystemAssetTarget(parsed.path)
    if parsed.scheme == 's3':
        from apps.themes.assets.s3 import S3AssetTarget
        from apps.themes.store import parse_s3_url
        return S3AssetTarget(*parse_s3_url(parsed))
    raise ImproperlyConfigured('THEME_ASSET_TARGET must be "cache", a file:// URL or an s3:// URL.')


def clean_asset_path(path):
    """A relative path under static/; raises ValueError for anything that could leave it."""
    if not isinstance(path, str) or not path or path.startswith('/') or '\\' in path or '\x00' in path:
        raise ValueError('Invalid theme asset path.')
    if any(part in ('', '.', '..') for part in path.split('/')):
        raise ValueError('Invalid theme asset path.')
    return posixpath.normpath(path)


def theme_asset_url(name, version, path):
    check_name_version(name, version)
    base = settings.THEME_ASSET_URL
    if not base.endswith('/'):
        base += '/'
    return f'{base}{name}/{quote(version)}/{quote(clean_asset_path(path))}'
