"""Shared helpers for themes tests. All names and keys are obviously fake (ACME-TEST)."""
import io
import json
import shutil
import tempfile
import zipfile
from pathlib import Path

from apps.themes.signing import generate_keypair

FIXTURES = Path(__file__).parent / 'fixtures'
FIXTURE_THEME = FIXTURES / 'acme-test-theme'


class TestKeys:
    """A platform and a partner test key pair, plus the THEME_TRUSTED_KEYS value that trusts both."""

    def __init__(self):
        self.platform_private, platform_public = generate_keypair()
        self.partner_private, partner_public = generate_keypair()
        self.trusted = {
            'acme-test-key-platform': {'public_key': platform_public, 'tier': 'platform'},
            'acme-test-key-partner': {'public_key': partner_public, 'tier': 'partner'},
        }


def copy_fixture_theme(name='acme-test-theme'):
    """A writable copy of the fixture theme in a new temporary folder, with `name` in its theme.json."""
    root = Path(tempfile.mkdtemp(prefix='acme-test-'))
    target = root / name
    shutil.copytree(FIXTURE_THEME, target)
    manifest = json.loads((target / 'theme.json').read_text())
    manifest['name'] = name
    (target / 'theme.json').write_text(json.dumps(manifest))
    return target


def make_zip(entries, manifest=None):
    """A zip from {name: bytes}; adds a valid theme.json unless one is given or `manifest` is False."""
    buffer = io.BytesIO()
    with zipfile.ZipFile(buffer, 'w', zipfile.ZIP_DEFLATED) as archive:
        if manifest is not False and 'theme.json' not in entries:
            archive.writestr('theme.json', (FIXTURE_THEME / 'theme.json').read_bytes())
        for name, data in entries.items():
            archive.writestr(name, data)
    return buffer.getvalue()
