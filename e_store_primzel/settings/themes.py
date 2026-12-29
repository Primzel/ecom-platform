"""External storefront themes (apps.themes). See docs/superpowers/specs/2026-12-24-external-themes-design.md."""
import json
import math
import os

from celery.schedules import crontab
from django.core.exceptions import ImproperlyConfigured

from .base import BASE_DIR, DEBUG

# Where signed theme packages are published: file:///path or s3://bucket/prefix[?endpoint=http://host:port].
THEME_STORE = os.getenv('THEME_STORE', 'file://' + os.path.join(BASE_DIR, '.theme-store'))
# Where uploaded store-theme packages wait, unsigned and never served, until validated and scanned (apps.themes.quarantine):
# file:///path or s3://bucket/prefix[?endpoint=...]. Must differ from THEME_STORE (check themes.E002).
THEME_QUARANTINE = os.getenv('THEME_QUARANTINE', 'file://' + os.path.join(BASE_DIR, '.theme-quarantine'))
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

# --- store-tier themes (docs/superpowers/specs/2026-12-24-store-uploaded-themes-design.md) -------------------------

# Template tag libraries a store-tier theme may {% load %}: a subset of THEME_ALLOWED_TAG_LIBRARIES. Store templates
# are compiled with only these libraries available (apps.themes.safe_template), whatever the upload lint says.
THEME_STORE_ALLOWED_TAG_LIBRARIES = frozenset({
    'i18n', 'l10n', 'static', 'theme_tags', 'menu_tags', 'banner_tags', 'category_tags', 'currency_filters',
    'image_tags', 'product_tags', 'purchase_info_tags', 'basket_tags', 'display_tags', 'string_filters',
})

# Apps whose models live only in the public schema. A store-tier template may never step into or out of their model
# instances, classes, querysets or managers. A test asserts this covers every app in SHARED_APPS that is not also in
# TENANT_APPS (apps without models are listed too, so a model added to one later is covered).
THEME_SHARED_ONLY_APP_LABELS = frozenset({
    'multitenancy', 'themes', 'subscriptions', 'mail', 'sites', 'django_tenants', 'payment_gateways',
    'widget_tweaks', 'haystack', 'treebeard', 'django_tables2', 'storages',
})

# The only context root names a store-tier template (and the platform templates it extends or includes) can see.
# Names the template binds itself ({% for %}, {% with %}, `as`) work as usual. Tuned against every storefront page.
# Not `view`: {{ view.get_context_data }} would bypass this list and get_queryset/get_object re-run queries.
THEME_STORE_CONTEXT_ROOTS = frozenset({
    'True', 'False', 'None', 'block', 'csrf_token', 'LANGUAGE_CODE', 'messages', 'request', 'user', 'form',
    # Catalogue, basket and checkout views
    'product', 'products', 'category', 'page_obj', 'paginator', 'summary', 'num_results', 'basket', 'order',
    'flatpage',
    # Checkout shipping address: the shopper's saved UserAddress rows. Each row is trusted only if its user_id is the
    # real shopper's pk (apps.themes.safe_template, checked per item); any other row renders empty.
    'addresses',
    # Context processors: store settings (setting, payment_methods, footer), Oscar metadata, search, checkout, preview
    'setting', 'payment_methods', 'footer', 'shop_name', 'shop_tagline', 'homepage_url', 'language_neutral_url_path',
    'search_form', 'anon_checkout_allowed', 'theme_preview',
})

# Platform templates a store-tier theme may {% extends %} or {% include %} besides its own templates/. Glob patterns
# (fnmatch), matched on the normalised template name. admin/, dashboard/ and oscar/dashboard/ are always refused.
THEME_STORE_PUBLIC_TEMPLATES = (
    'base.html', 'layout.html', 'oscar/layout.html', 'oscar/partials/*.html',
)

# The only template names a store-tier theme may ship (AC-6, CM-7, SC-18). An allow-list: the storefront templates the
# eggs theme and Oscar's storefront use, plus theme-owned folders (theme/, partials/, layout/) that no platform view
# renders. The upload lint refuses any other file (rule `template-path`), and on a store-tier store the loader never
# serves one: the platform's template is used instead. Glob patterns matched per path segment (`*` never crosses a
# `/`); a final `**` matches one or more segments. THEME_STORE_REFUSED_TEMPLATES always wins over this list, and
# payment templates (THEME_STORE_PLATFORM_TEMPLATES) stay platform-only.
THEME_STORE_TEMPLATE_ALLOW = (
    'base.html', 'layout.html',
    'oscar/base.html', 'oscar/layout.html', 'oscar/layout_2_col.html', 'oscar/layout_3_col.html',
    'oscar/partials/**',
    'oscar/catalogue/**', 'oscar/basket/**', 'oscar/checkout/**', 'oscar/customer/**', 'oscar/offer/**',
    'oscar/search/**', 'oscar/promotions/**', 'oscar/wishlists/**',
    'oscar/registration/password_reset_form.html', 'oscar/registration/password_reset_done.html',
    'oscar/registration/password_reset_confirm.html', 'oscar/registration/password_reset_complete.html',
    'flatpages/**',
    'theme/**', 'partials/**', 'layout/**',
)

# Template names a store-tier theme may never ship or override, whatever THEME_STORE_TEMPLATE_ALLOW says: staff and
# admin pages, Django's auth (registration/) pages and error pages. Same glob syntax.
THEME_STORE_REFUSED_TEMPLATES = (
    'admin/**', 'dashboard/**', 'oscar/dashboard/**', 'registration/**',
    '400.html', '403.html', '403_csrf.html', '404.html', '500.html',
    'oscar/403.html', 'oscar/404.html', 'oscar/500.html', 'oscar/error.html',
)

# Blocks that a platform template a store theme can extend renders INSIDE a <script> element (Oscar's onbodyload in
# oscar/base.html, extratracking in oscar/partials/google_analytics.html). Platform inline scripts carry the CSP nonce,
# so a store template may never define one (upload lint rule `script-block`), and the platform renders the nonced ones
# with {% scriptblock %}, which ignores store-tier overrides. apps/themes/tests/test_script_blocks.py fails if a public
# platform template gains a block inside a <script> that is not listed here.
THEME_STORE_SCRIPT_BLOCKS = frozenset({'onbodyload', 'extratracking'})

# Platform templates that hold payment forms and payment scripts (PCI DSS 6.4.3). On a store-tier store they are always
# rendered from the platform's templates, whatever the store theme ships (apps.themes.loader), and the upload lint
# refuses a store package that contains one (rule `platform-template`). Glob patterns, as THEME_STORE_PUBLIC_TEMPLATES.
THEME_STORE_PLATFORM_TEMPLATES = (
    'oscar/checkout/payment_details.html', 'oscar/checkout/preview.html', 'oscar/checkout/partials/*.html',
    'oscar/checkout/payment_method.html',
)

# Extra img-src sources for pages rendered with a store-tier theme (apps.dashboard.integrations.csp.store_img_sources),
# comma-separated origins: e.g. a media CDN. The static and media origins and the store's own S3 media bucket are
# already included. Every source added here is a place theme JS can send data to in an image URL: keep it short.
THEME_STORE_CSP_IMG_SOURCES = tuple(
    source.strip() for source in os.getenv('THEME_STORE_CSP_IMG_SOURCES', '').split(',') if source.strip())

# Largest store template the upload lint will read, in bytes (rule `file-too-large`).
THEME_STORE_MAX_TEMPLATE_BYTES = 512 * 1024

# Largest total size of a store package's templates (rule `package-too-large`, checked before any file is linted).
THEME_STORE_MAX_TEMPLATE_TOTAL_BYTES = 5 * 1024 * 1024

# The platform's signing key for store-tier packages (the only key trusted with tier "store"). The id must be listed in
# THEME_TRUSTED_KEYS with tier "store"; the file is the private PEM mounted from the secrets store. Never set key
# material here or in the repository. Both empty means store uploads cannot be signed (apps.themes.store_signing).
THEME_STORE_SIGNING_KEY_ID = os.getenv('THEME_STORE_SIGNING_KEY_ID', '')
THEME_STORE_SIGNING_KEY_FILE = os.getenv('THEME_STORE_SIGNING_KEY_FILE', '')

# The store schema the platform review renders submitted store themes against (synthetic ACME-TEST data from
# seed_sandbox), via a 15-minute signed link (apps.themes.services.sandbox_preview_url). It must be a dedicated
# store with a primary domain, never the public schema (check themes.W004) and never a real store.
THEME_REVIEW_SANDBOX_SCHEMA = os.getenv('THEME_REVIEW_SANDBOX_SCHEMA', 'acme_test_sandbox')

# The malware scanner: a self-hosted clamd, reached as tcp://host:port or unix:///path. Uploads are never signed
# unless this scanner says clean; if it cannot answer, the upload fails (apps.themes.scan).
THEME_CLAMD_ADDRESS = os.getenv('THEME_CLAMD_ADDRESS', 'tcp://clamd:3310')


def positive_seconds(name, default):
    """A positive, finite number of seconds from the environment (floats allowed); anything else refuses to start."""
    raw = os.getenv(name, default)
    try:
        value = float(raw)
    except (TypeError, ValueError):
        raise ImproperlyConfigured('%s must be a positive number of seconds.' % name) from None
    if not math.isfinite(value) or value <= 0:
        raise ImproperlyConfigured('%s must be a positive number of seconds.' % name)
    return value


THEME_CLAMD_TIMEOUT = positive_seconds('THEME_CLAMD_TIMEOUT', '30')
# Largest single buffer scan_bytes will send. Keep it below StreamMaxLength in clamav/clamd.conf (32M): anything
# larger is refused with ScanTooLarge, never sent and never marked clean.
THEME_CLAMD_STREAM_MAX_BYTES = int(os.getenv('THEME_CLAMD_STREAM_MAX_BYTES', str(25 * 1024 * 1024)))

# --- Celery for store themes (apps.themes.tasks) --------------------------------------------------------------------
# Everything themes runs on its own low-priority queue, served by a dedicated worker (`-Q themes_uploads`); the default
# workers (`-Q celery_app`) never see it. The tasks also name the queue themselves: process_store_upload is named
# `themes.process_store_upload`, which the app-path glob below does not match.
CELERY_TASK_ROUTES = {
    'apps.themes.tasks.*': {'queue': 'themes_uploads'},
    'themes.*': {'queue': 'themes_uploads'},
}
# Daily jobs. Beat reads this in-file schedule (django_celery_beat is not installed, and no other settings module defines
# CELERY_BEAT_SCHEDULE or CELERY_TASK_ROUTES; settings/__init__ star-imports, so a later definition would replace this).
CELERY_BEAT_SCHEDULE = {
    'themes-cleanup-quarantine': {
        'task': 'themes.cleanup_quarantine', 'schedule': crontab(hour=3, minute=15),
        'options': {'queue': 'themes_uploads'},
    },
    'themes-enforce-custom-theme-entitlements': {
        'task': 'themes.enforce_custom_theme_entitlements', 'schedule': crontab(hour=3, minute=45),
        'options': {'queue': 'themes_uploads'},
    },
}

# Compiled theme templates kept per process (apps.themes.compiled_cache), keyed by file path, content digest, template
# class and engine: every request still reads the file, and only identical bytes reuse a compiled template. A bounded
# LRU; 0 keeps nothing.
THEME_COMPILED_TEMPLATE_CACHE_SIZE = int(os.getenv('THEME_COMPILED_TEMPLATE_CACHE_SIZE', '512'))
