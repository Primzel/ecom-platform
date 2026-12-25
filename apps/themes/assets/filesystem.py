import shutil
import tempfile
from pathlib import Path

from apps.themes.manifest import check_name_version


class FileSystemAssetTarget:
    """A folder an HTTP server (nginx) serves at THEME_ASSET_URL: <root>/<name>/<version>/<path>."""

    def __init__(self, root):
        self.root = Path(root)

    def publish(self, name, version, static_dir):
        check_name_version(name, version)
        target = self.root / name / version
        if target.exists():
            return
        target.parent.mkdir(parents=True, exist_ok=True)
        staging = Path(tempfile.mkdtemp(prefix=f'.tmp-{version}-', dir=target.parent))
        try:
            if Path(static_dir).is_dir():
                shutil.copytree(static_dir, staging, dirs_exist_ok=True, symlinks=False)
            staging.chmod(0o755)
            staging.rename(target)
        except OSError:
            shutil.rmtree(staging, ignore_errors=True)
            if not target.exists():
                raise

    def unpublish(self, name, version):
        """Remove a published version's folder (revoke, reject, takedown, purge). Missing is fine."""
        check_name_version(name, version)
        target = self.root / name / version
        if target.is_symlink():
            target.unlink()
        elif target.exists():
            shutil.rmtree(target)
