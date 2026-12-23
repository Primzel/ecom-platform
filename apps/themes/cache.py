"""Per-instance cache of unpacked theme versions: <THEME_CACHE_DIR>/<name>/<version>/{theme.json,templates,static}.

`ensure()` is the only code that turns a package into files on disk. It verifies the signature (trusted key of the
theme's tier) and the SHA-256 recorded at install, re-validates the archive, unpacks into a temporary folder and
renames it into place. A version folder exists only once it is complete (it holds `.ok`). Workers on one host are
serialised with a file lock; instances on other hosts each fill their own cache.
"""
import fcntl
import logging
import shutil
import threading
import uuid
from pathlib import Path

from django.conf import settings

from apps.themes.audit import audit
from apps.themes.errors import SignatureInvalid, ThemeError, ThemeUnavailable
from apps.themes.manifest import check_name_version
from apps.themes.package import digest, extract, read_package, sha256
from apps.themes.signing import verify
from apps.themes.store import get_store

logger = logging.getLogger(__name__)
READY_MARKER = '.ok'


class LocalThemeCache:
    def __init__(self, root, store):
        self.root = Path(root)
        self.store = store
        self._ready = set()

    def path(self, name, version):
        """The folder of a complete cached version, or None."""
        check_name_version(name, version)
        folder = self.root / name / version
        if folder in self._ready or (folder / READY_MARKER).is_file():
            self._ready.add(folder)
            return folder
        return None

    def ensure(self, theme_version):
        """Return the cached folder of a ThemeVersion, fetching and verifying it first if needed."""
        name, version = theme_version.theme.name, theme_version.version
        ready = self.path(name, version)
        if ready is not None:
            return ready
        folder = self.root / name / version
        folder.parent.mkdir(parents=True, exist_ok=True)
        # flock locks belong to the open file, so this also serialises threads of one process.
        with open(folder.parent / f'{version}.lock', 'w') as lock_file:
            fcntl.flock(lock_file, fcntl.LOCK_EX)
            try:
                ready = self.path(name, version)
                if ready is not None:
                    return ready
                self._fill(theme_version, folder)
                self._ready.add(folder)
                return folder
            finally:
                fcntl.flock(lock_file, fcntl.LOCK_UN)

    def _fill(self, theme_version, folder):
        name, version = theme_version.theme.name, theme_version.version
        for stale in folder.parent.glob(f'.tmp-{version}-*'):
            shutil.rmtree(stale, ignore_errors=True)
        try:
            package, signature = self.store.get(name, version)
        except ThemeError as error:
            self._fail(theme_version, 'store')
            raise ThemeUnavailable(f'{name}@{version} could not be fetched from the theme store.') from error
        except Exception as error:  # any backend failure (network, permissions) means the theme is unavailable
            logger.exception('Theme store read failed for %s@%s', name, version)
            self._fail(theme_version, 'store')
            raise ThemeUnavailable(f'{name}@{version} could not be fetched from the theme store.') from error
        if sha256(package) != theme_version.sha256:
            self._fail(theme_version, 'checksum')
            raise ThemeUnavailable(f'{name}@{version} does not match the checksum recorded at install.')
        try:
            verify(signature, digest(package), expected_tier=theme_version.theme.tier)
        except SignatureInvalid:
            self._fail(theme_version, 'signature')
            raise
        manifest, archive = read_package(package)
        if (manifest.name, manifest.version) != (name, version):
            self._fail(theme_version, 'manifest')
            raise ThemeUnavailable(f'{name}@{version} holds a different theme.json name or version.')

        staging = folder.parent / f'.tmp-{version}-{uuid.uuid4().hex}'
        try:
            extract(archive, staging)
            (staging / READY_MARKER).write_text(theme_version.sha256)
            if folder.exists():  # an incomplete folder (no .ok), for example left by hand: replace it
                shutil.rmtree(folder)
            staging.rename(folder)
        except Exception:
            shutil.rmtree(staging, ignore_errors=True)
            self._fail(theme_version, 'unpack')
            raise

    def _fail(self, theme_version, reason):
        audit('cache_fill', theme=theme_version.theme.name, version=theme_version.version, result=f'error:{reason}')


_caches = {}
_caches_lock = threading.Lock()


def get_cache():
    """The process-wide cache for the current settings (tests that override settings get their own)."""
    key = (settings.THEME_CACHE_DIR, settings.THEME_STORE)
    with _caches_lock:
        if key not in _caches:
            _caches[key] = LocalThemeCache(settings.THEME_CACHE_DIR, get_store())
        return _caches[key]
