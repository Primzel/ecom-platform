"""Every entitlement the code enforces is declared here, and only here.

Admins set values per tier in the platform admin; they cannot create keys. A key with no
value for a tier falls back to `default` (deny by default: feature off, limit 0).
"""
from dataclasses import dataclass

from django.core.exceptions import ImproperlyConfigured

FEATURE = 'feature'
LIMIT = 'limit'


@dataclass(frozen=True)
class Definition:
    key: str
    kind: str
    label: str
    group: str
    default: object  # bool for features; int >= 0, or None for unlimited, for limits
    display_order: int
    description: str = ''


_REGISTRY = {}


def register(key, kind, label, group, default, description=''):
    if key in _REGISTRY:
        raise ImproperlyConfigured('Entitlement {} is registered twice.'.format(key))
    if kind == FEATURE:
        if not isinstance(default, bool):
            raise ImproperlyConfigured('Feature {} needs a bool default.'.format(key))
    elif kind == LIMIT:
        if default is not None and (isinstance(default, bool) or not isinstance(default, int) or default < 0):
            raise ImproperlyConfigured('Limit {} needs an int >= 0 or None default.'.format(key))
    else:
        raise ImproperlyConfigured('Entitlement {} has unknown kind {!r}.'.format(key, kind))
    definition = Definition(key, kind, label, group, default, len(_REGISTRY), description)
    _REGISTRY[key] = definition
    return definition


def get(key):
    return _REGISTRY.get(key)


def all_definitions():
    return list(_REGISTRY.values())


# --- First-version catalogue (spec: "Entitlement catalogue") ---------------------------------
_CATALOGUE = [
    ('dashboard.banners', FEATURE, 'Banners editor', 'Dashboard', False),
    ('dashboard.navigation_menus', FEATURE, 'Navigation menu editor', 'Dashboard', False),
    ('dashboard.pages', FEATURE, 'Pages', 'Dashboard', False),
    ('dashboard.offers', FEATURE, 'Offers and ranges', 'Dashboard', False),
    ('dashboard.vouchers', FEATURE, 'Vouchers', 'Dashboard', False),
    ('dashboard.reviews', FEATURE, 'Reviews', 'Dashboard', False),
    ('dashboard.reports', FEATURE, 'Reports', 'Dashboard', False),
    ('dashboard.communications', FEATURE, 'Email templates', 'Dashboard', False),
    ('catalogue.import_prestashop', FEATURE, 'PrestaShop import', 'Catalogue', False),
    ('catalogue.import_woocommerce', FEATURE, 'WooCommerce import', 'Catalogue', False),
    ('payments.gateway.cod', FEATURE, 'Cash on delivery', 'Payments', True),
    ('payments.gateway.stripe', FEATURE, 'Stripe', 'Payments', False),
    ('payments.gateway.paypal', FEATURE, 'PayPal', 'Payments', False),
    ('payments.gateway.easypaisa', FEATURE, 'Easypaisa', 'Payments', False),
    ('branding.remove_powered_by', FEATURE, 'Remove "Powered by" credit', 'Branding and support', False),
    ('support.priority', FEATURE, 'Priority support', 'Branding and support', False),
    ('catalogue.max_products', LIMIT, 'Products', 'Limits', 0),
    ('catalogue.max_categories', LIMIT, 'Categories', 'Limits', 0),
    ('staff.max_users', LIMIT, 'Staff users', 'Limits', 0),
    ('domains.max_custom', LIMIT, 'Custom domains', 'Limits', 0),
    ('integrations.catalog', FEATURE, 'Analytics integrations', 'Storefront', False),
    ('integrations.custom_scripts', FEATURE, 'Custom scripts', 'Storefront', False),
    ('themes.custom_themes', FEATURE, 'Custom themes', 'Storefront', False),
    ('themes.custom_themes_max', LIMIT, 'Custom themes allowed', 'Limits', 0),
    ('themes.custom_theme_versions_kept', LIMIT, 'Custom theme versions kept', 'Limits', 0),
    ('themes.custom_theme_max_bytes', LIMIT, 'Custom theme upload size (bytes)', 'Limits', 0),
    ('themes.custom_theme_uploads_per_hour', LIMIT, 'Custom theme uploads per hour', 'Limits', 0),
]

for _key, _kind, _label, _group, _default in _CATALOGUE:
    register(_key, _kind, _label, _group, _default)
