"""theme.json: parse, validate, and check platform compatibility."""
import json
import os
import re
from dataclasses import dataclass, field

from django.conf import settings
from packaging.specifiers import InvalidSpecifier, SpecifierSet
from packaging.version import InvalidVersion, Version

from apps.themes.errors import IncompatiblePlatform, ManifestInvalid, PackageInvalid

SCHEMA_VERSION = 1
NAME_RE = re.compile(r'^[a-z][a-z0-9_-]{1,49}$')
# store_theme_name() gives store themes `s<tenant pk>-<slug>`: no platform or partner theme may take such a name.
STORE_NAME_RE = re.compile(r'^s\d+-')
RESERVED_NAME_MESSAGE = 'Theme names starting with s<number>- are reserved for store themes.'
# Strict semver, with an optional pre-release such as 1.4.0-dev.3 (used by the dev loop).
VERSION_RE = re.compile(r'^(0|[1-9]\d*)\.(0|[1-9]\d*)\.(0|[1-9]\d*)(-[0-9A-Za-z.-]{1,30})?$')
# 'store' manifests are written by the upload pipeline only; services._install refuses them (store_signing).
TIERS = ('platform', 'partner', 'store')
REQUIRED = ('schema', 'name', 'version', 'display_name', 'author', 'tier', 'platform', 'template_tags')
OPTIONAL = ('parent', 'preview')


def semver_key(version):
    """Sort key for VERSION_RE versions: releases sort after their own pre-releases."""
    match = VERSION_RE.match(version)
    if not match:
        return (-1, -1, -1, 0, ())
    major, minor, patch, pre = match.groups()
    pre_parts = tuple((0, int(p), '') if p.isdigit() else (1, 0, p) for p in pre[1:].split('.')) if pre else ()
    return (int(major), int(minor), int(patch), 0 if pre else 1, pre_parts)


def check_name_version(name, version):
    """Guard for anything that turns a name and version into a path or key."""
    if not isinstance(name, str) or not NAME_RE.match(name) or not isinstance(version, str) \
            or not VERSION_RE.match(version):
        raise ManifestInvalid('Invalid theme name or version.')


@dataclass(frozen=True)
class Manifest:
    name: str
    version: str
    display_name: str
    author: str
    tier: str
    platform: str
    template_tags: tuple = field(default_factory=tuple)
    parent: str | None = None
    preview: str | None = None

    def as_dict(self):
        return {'schema': SCHEMA_VERSION, 'name': self.name, 'version': self.version,
                'display_name': self.display_name, 'author': self.author, 'tier': self.tier,
                'platform': self.platform, 'template_tags': list(self.template_tags),
                'parent': self.parent, 'preview': self.preview}


def _text(data, key, max_length):
    value = data[key]
    if not isinstance(value, str) or not value.strip() or len(value) > max_length:
        raise ManifestInvalid(f'"{key}" must be text of 1 to {max_length} characters.')
    return value


def parse_manifest(raw):
    """Parse theme.json bytes into a Manifest. Raises ManifestInvalid with a message safe to show an admin."""
    try:
        data = json.loads(raw)
    except (TypeError, ValueError, UnicodeDecodeError):
        raise ManifestInvalid('theme.json is not valid JSON.')
    if not isinstance(data, dict):
        raise ManifestInvalid('theme.json must be a JSON object.')
    missing = [key for key in REQUIRED if key not in data]
    if missing:
        raise ManifestInvalid('theme.json is missing: ' + ', '.join(missing) + '.')
    unknown = sorted(set(data) - set(REQUIRED) - set(OPTIONAL))
    if unknown:
        raise ManifestInvalid('theme.json has unknown keys: ' + ', '.join(unknown) + '.')
    if data['schema'] != SCHEMA_VERSION:
        raise ManifestInvalid(f'Unsupported theme.json schema; expected {SCHEMA_VERSION}.')

    name = data['name']
    if not isinstance(name, str) or not NAME_RE.match(name):
        raise ManifestInvalid('"name" must be 2-50 lowercase letters, digits, "-" or "_", starting with a letter.')
    version = data['version']
    if not isinstance(version, str) or not VERSION_RE.match(version):
        raise ManifestInvalid('"version" must be semantic, like 1.4.0.')
    tier = data['tier']
    if tier not in TIERS:
        raise ManifestInvalid('"tier" must be "platform", "partner" or "store".')
    if tier != 'store' and STORE_NAME_RE.match(name):  # store manifests are renamed server-side anyway
        raise PackageInvalid(RESERVED_NAME_MESSAGE)
    platform = _text(data, 'platform', 100)
    try:
        SpecifierSet(platform)
    except InvalidSpecifier:
        raise ManifestInvalid('"platform" must be a version range, like ">=0.1,<1".')
    if data.get('parent') is not None:
        raise ManifestInvalid('"parent" is reserved and must be null.')

    tags = data['template_tags']
    if not isinstance(tags, list) or not all(isinstance(tag, str) for tag in tags):
        raise ManifestInvalid('"template_tags" must be a list of library names.')
    not_allowed = sorted(set(tags) - set(settings.THEME_ALLOWED_TAG_LIBRARIES))
    if not_allowed:
        raise ManifestInvalid('Template tag libraries not allowed: ' + ', '.join(not_allowed) + '.')

    preview = data.get('preview')
    if preview is not None and (not isinstance(preview, str) or not preview.startswith('static/')
                                or '..' in preview.split('/')):
        raise ManifestInvalid('"preview" must be a path under static/.')

    return Manifest(name=name, version=version, display_name=_text(data, 'display_name', 100),
                    author=_text(data, 'author', 100), tier=tier, platform=platform,
                    template_tags=tuple(sorted(set(tags))), parent=None, preview=preview)


def platform_version():
    """This platform's version, from the repository's VERSION file."""
    with open(os.path.join(settings.BASE_DIR, 'VERSION')) as handle:
        return handle.read().strip()


def check_platform(manifest, version=None):
    """Raise IncompatiblePlatform unless this platform's version is inside the theme's range."""
    version = version or platform_version()
    try:
        compatible = Version(version) in SpecifierSet(manifest.platform)
    except InvalidVersion:
        compatible = False
    if not compatible:
        raise IncompatiblePlatform(f'{manifest.name}@{manifest.version} needs platform {manifest.platform}; '
                                   f'this platform is {version}.')
