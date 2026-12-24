"""Build, read and extract theme packages (zip files).

Builds are reproducible: entries are sorted, timestamps and permissions fixed, and theme.json rewritten canonically,
so the same source always gives the same bytes and digest. Reading runs every validator before anything is used.
"""
import hashlib
import io
import json
import os
import zipfile
from pathlib import Path

from django.utils._os import safe_join

from apps.themes.errors import ManifestInvalid, PackageInvalid
from apps.themes.manifest import VERSION_RE, parse_manifest
from apps.themes.validate import MANIFEST_NAME, validate_entries, validate_svg, validate_template_loads

FIXED_DATE = (1980, 1, 1, 0, 0, 0)
FILE_MODE = 0o644 << 16
CONTENT_DIRS = ('templates', 'static')


def sha256(data):
    return hashlib.sha256(data).hexdigest()


def digest(data):
    return hashlib.sha256(data).digest()


def _source_files(source_dir):
    """Relative paths of the files to package. Hidden files (.DS_Store, .gitkeep) are skipped."""
    files = []
    for top in CONTENT_DIRS:
        root = source_dir / top
        if not root.is_dir():
            continue
        for dirpath, dirnames, filenames in os.walk(root, followlinks=False):
            dirnames[:] = sorted(d for d in dirnames if not d.startswith('.'))
            for filename in filenames:
                if filename.startswith('.'):
                    continue
                path = Path(dirpath) / filename
                if path.is_symlink():
                    raise PackageInvalid(f'Symbolic links are not allowed: {path.relative_to(source_dir)}.')
                files.append(path.relative_to(source_dir).as_posix())
    return sorted(files)


def _entry(archive, name, data):
    info = zipfile.ZipInfo(name, date_time=FIXED_DATE)
    info.external_attr = FILE_MODE
    info.compress_type = zipfile.ZIP_DEFLATED
    archive.writestr(info, data)


def build_package(source_dir, version_override=None):
    """Package a theme source folder. Returns (Manifest, zip bytes); raises ManifestInvalid or PackageInvalid."""
    source_dir = Path(source_dir)
    manifest_path = source_dir / MANIFEST_NAME
    if not manifest_path.is_file():
        raise ManifestInvalid(f'No {MANIFEST_NAME} in {source_dir.name}.')
    try:
        raw = json.loads(manifest_path.read_bytes())
    except (ValueError, UnicodeDecodeError):
        raise ManifestInvalid('theme.json is not valid JSON.')
    if not isinstance(raw, dict):
        raise ManifestInvalid('theme.json must be a JSON object.')
    if version_override is not None:
        if not VERSION_RE.match(version_override):
            raise ManifestInvalid('The version override must be semantic, like 1.4.0-dev.1.')
        raw['version'] = version_override
    manifest = parse_manifest(json.dumps(raw))

    buffer = io.BytesIO()
    with zipfile.ZipFile(buffer, 'w') as archive:
        _entry(archive, MANIFEST_NAME, json.dumps(manifest.as_dict(), sort_keys=True, indent=2).encode('utf-8'))
        for name in _source_files(source_dir):
            _entry(archive, name, (source_dir / name).read_bytes())
    data = buffer.getvalue()
    read_package(data)  # the same checks an installer runs
    return manifest, data


def read_package(data):
    """Open and fully validate package bytes. Returns (Manifest, ZipFile)."""
    try:
        archive = zipfile.ZipFile(io.BytesIO(data))
    except zipfile.BadZipFile:
        raise PackageInvalid('The package is not a valid zip file.')
    validate_entries(archive.infolist())
    manifest = parse_manifest(archive.read(MANIFEST_NAME))
    templates = {}
    for info in archive.infolist():
        if info.is_dir():
            continue
        if info.filename.startswith('templates/'):
            try:
                templates[info.filename] = archive.read(info).decode('utf-8')
            except UnicodeDecodeError:
                raise PackageInvalid('A template is not UTF-8 text.', path=info.filename)
        elif info.filename.lower().endswith('.svg'):
            validate_svg(info.filename, archive.read(info))
    validate_template_loads(manifest, templates)
    return manifest, archive


def extract(archive, destination):
    """Write a validated package's files under `destination`. Every path goes through safe_join."""
    destination = Path(destination)
    for info in archive.infolist():
        if info.is_dir():
            continue
        target = Path(safe_join(str(destination), info.filename))
        target.parent.mkdir(parents=True, exist_ok=True)
        with archive.open(info) as source, open(target, 'wb') as handle:
            handle.write(source.read())
