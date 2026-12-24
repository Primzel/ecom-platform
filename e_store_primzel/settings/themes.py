"""External storefront themes (apps.themes). See docs/superpowers/specs/2026-12-24-external-themes-design.md."""
import json
import os

from .base import BASE_DIR, DEBUG

# Where signed theme packages are published: file:///path or s3://bucket/prefix[?endpoint=http://host:port].
THEME_STORE = os.getenv('THEME_STORE', 'file://' + os.path.join(BASE_DIR, '.theme-store'))
# Per-instance cache of unpacked theme versions (local disk: EBS, emptyDir, a VPS disk).
THEME_CACHE_DIR = os.getenv('THEME_CACHE_DIR', os.path.join(BASE_DIR, '.theme-cache'))
# Where theme static files are published at install: "cache" (dev/test: Django serves them from the cache),
# file:///var/www/theme-assets (nginx) or s3://bucket/prefix (CDN).
THEME_ASSET_TARGET = os.getenv('THEME_ASSET_TARGET', 'cache')
THEME_ASSET_URL = os.getenv('THEME_ASSET_URL', '/theme-assets/')
THEME_SERVE_ASSETS = os.getenv('THEME_SERVE_ASSETS', str(DEBUG)).lower() in ('1', 'true', 'yes')

# Public keys trusted to sign theme packages: {"<key_id>": {"public_key": "<base64>", "tier": "platform"|"partner"}}.
# Signature checks are always on; there is no setting to turn them off.
THEME_TRUSTED_KEYS = json.loads(os.getenv('THEME_TRUSTED_KEYS', '{}') or '{}')

# Template tag libraries a theme may {% load %}. A theme declares the ones it uses in theme.json.
# Dev loop only (manage.py theme dev): a per-machine key, created on first use, trusted only when this is on.
THEME_DEV_KEY_FILE = os.getenv('THEME_DEV_KEY_FILE', '~/.config/primzel/theme-dev-key')
THEME_TRUST_DEV_KEY = DEBUG and os.getenv('THEME_TRUST_DEV_KEY', 'true').lower() in ('1', 'true', 'yes')

THEME_ALLOWED_TAG_LIBRARIES = frozenset({
    'i18n', 'l10n', 'tz', 'static', 'theme_tags', 'announcement_tags',
    'basket_tags', 'banner_tags', 'category_tags', 'currency_filters', 'dashboard_tags', 'display_tags',
    'form_tags', 'history_tags', 'image_tags', 'integrations_tags', 'menu_tags', 'partner_tags',
    'primzel_tags', 'product_tags', 'purchase_info_tags', 'reviews_tags', 'shipping_tags', 'string_filters',
    'widget_tweaks', 'wishlist_tags',
})

THEME_MAX_FILES = int(os.getenv('THEME_MAX_FILES', '5000'))
THEME_MAX_UNPACKED_BYTES = int(os.getenv('THEME_MAX_UNPACKED_BYTES', str(100 * 1024 * 1024)))

# Tests run against a temporary theme store holding the real themes, signed with a key made for that run only.
TEST_RUNNER = 'apps.themes.testing.ThemeAwareTestRunner'
