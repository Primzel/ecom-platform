"""The ACME-TEST catalogue theme (fixtures/acme-test-catalogue-theme) for the isolation, query-count, render-budget and
end-to-end tests. It overrides the catalogue listing (browse.html, product card, stock record) and passes the store
lint. The same files can be packaged as a store upload or installed as a platform-tier theme, so a comparison of the
two differs only in the tier. All data is obviously fake (ACME-TEST).
"""
import io
import json
import shutil
import tempfile
import zipfile
from pathlib import Path

FIXTURE = Path(__file__).parent / 'fixtures' / 'acme-test-catalogue-theme'
MARKER_PLACEHOLDER = 'ACME-TEST-MARKER'


def _files(marker):
    files = {}
    for path in sorted(FIXTURE.rglob('*')):
        if path.is_file() and path.name != 'theme.json':
            data = path.read_bytes()
            if path.suffix == '.html':
                data = data.replace(MARKER_PLACEHOLDER.encode(), marker.encode())
            files[path.relative_to(FIXTURE).as_posix()] = data
    return files


def _manifest(**overrides):
    manifest = json.loads((FIXTURE / 'theme.json').read_text())
    manifest.update(overrides)
    return manifest


def catalogue_zip(marker, version='1.0.0', name='acme-test-catalogue-theme'):
    """Store upload bytes with `marker` in the listing page."""
    buffer = io.BytesIO()
    with zipfile.ZipFile(buffer, 'w', zipfile.ZIP_DEFLATED) as archive:
        archive.writestr('theme.json', json.dumps(_manifest(name=name, version=version)))
        for entry, data in _files(marker).items():
            archive.writestr(entry, data)
    return buffer.getvalue()


def catalogue_source(marker, name, tier='platform', version='1.0.0'):
    """A theme source folder (for ThemeTestMixin.install_theme) with the same files. Removed by the caller."""
    root = Path(tempfile.mkdtemp(prefix='acme-test-catalogue-'))
    target = root / name
    for entry, data in _files(marker).items():
        path = target / entry
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_bytes(data)
    (target / 'theme.json').write_text(json.dumps(_manifest(name=name, version=version, tier=tier)))
    return target


def remove_source(target):
    shutil.rmtree(Path(target).parent, ignore_errors=True)


def make_products(count, prefix='ACME-TEST-PRODUCT'):
    """Public standalone products with a GBP stock record each, in connection.tenant's schema."""
    from apps.catalogue.tests.utils import make_standalone
    return [make_standalone(title=f'{prefix}-{index:03d}', price=f'{index + 1}.00') for index in range(count)]
