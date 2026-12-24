import os
import tempfile
from pathlib import Path

from apps.themes.errors import VersionExists, VersionNotFound
from apps.themes.manifest import check_name_version, semver_key
from apps.themes.store import PACKAGE, SIGNATURE


class FileSystemStore:
    """A folder: local disk, a bind mount, NFS or EFS. Each version is written to a temporary folder and renamed into
    place, so readers never see half a version and an existing version can't be replaced."""

    def __init__(self, root):
        self.root = Path(root)

    def _dir(self, name, version):
        check_name_version(name, version)
        return self.root / name / version

    def put(self, name, version, package, signature):
        target = self._dir(name, version)
        if target.exists():
            raise VersionExists(f'{name}@{version} is already published.')
        target.parent.mkdir(parents=True, exist_ok=True)
        staging = Path(tempfile.mkdtemp(prefix=f'.tmp-{version}-', dir=target.parent))
        (staging / PACKAGE).write_bytes(package)
        (staging / SIGNATURE).write_bytes(signature)
        try:
            os.rename(staging, target)  # fails if another writer got there first
        except OSError:
            for path in staging.iterdir():
                path.unlink()
            staging.rmdir()
            raise VersionExists(f'{name}@{version} is already published.')

    def get(self, name, version):
        target = self._dir(name, version)
        try:
            return (target / PACKAGE).read_bytes(), (target / SIGNATURE).read_bytes()
        except FileNotFoundError:
            raise VersionNotFound(f'{name}@{version} is not in the theme store.')

    def delete(self, name, version):
        """Remove a version (signature first, so it stops counting as published). Only for an orphan that no
        ThemeVersion row refers to: a failed store upload. Missing is not an error."""
        target = self._dir(name, version)
        for filename in (SIGNATURE, PACKAGE):
            try:
                (target / filename).unlink()
            except FileNotFoundError:
                pass
        try:
            target.rmdir()
        except FileNotFoundError:
            pass

    def exists(self, name, version):
        return (self._dir(name, version) / SIGNATURE).is_file()

    def versions(self, name):
        folder = self.root / name
        if not folder.is_dir():
            return []
        found = [p.name for p in folder.iterdir() if not p.name.startswith('.') and (p / SIGNATURE).is_file()]
        return sorted(found, key=semver_key)
