from django.conf import settings
from django.shortcuts import resolve_url
from django.urls import NoReverseMatch, reverse

# Path prefixes under the dashboard root, as mounted in apps/dashboard/apps.py → entitlement key.
# Anything not listed here is not gated by tiers (staff-only rules still apply).
DASHBOARD_PREFIX_FEATURES = {
    # Longer prefix first: feature_for_path returns the first match. Activity is open to either integrations
    # entitlement, which one key can't express, so it is not gated here; ActivityView checks it (and audits).
    'integrations/activity/': None,
    'integrations/scripts/': 'integrations.custom_scripts',
    'integrations/': 'integrations.catalog',
    # The chooser at theme/ stays ungated; only the store's own custom themes need the entitlement.
    'theme/my/': 'themes.custom_themes',
    'banners/': 'dashboard.banners',
    'menus/': 'dashboard.navigation_menus',
    'partner-configurable-menu/': 'dashboard.navigation_menus',
    'pages/': 'dashboard.pages',
    'offers/': 'dashboard.offers',
    'ranges/': 'dashboard.offers',
    'vouchers/': 'dashboard.vouchers',
    'reviews/': 'dashboard.reviews',
    'reports/': 'dashboard.reports',
    'comms/': 'dashboard.communications',
}

# Django admin app labels (as served under the admin root) → entitlement key, so /admin/ can't bypass the gates.
ADMIN_APP_FEATURES = {
    'banners': 'dashboard.banners',
    'configurable_menu': 'dashboard.navigation_menus',
    'flatpages': 'dashboard.pages',
    'offer': 'dashboard.offers',
    'voucher': 'dashboard.vouchers',
    'reviews': 'dashboard.reviews',
    'communication': 'dashboard.communications',
}


def dashboard_root():
    return reverse('dashboard:index')


def admin_root():
    return _safe_reverse('admin:index')


def feature_for_path(path):
    root = dashboard_root()
    if path.startswith(root):
        rest = path[len(root):]
        for prefix, key in DASHBOARD_PREFIX_FEATURES.items():
            if rest.startswith(prefix):
                return key
        return None
    admin = admin_root()
    if admin and path.startswith(admin):
        label = path[len(admin):].split('/', 1)[0]
        return ADMIN_APP_FEATURES.get(label)
    return None


def _safe_reverse(name):
    try:
        return reverse(name)
    except NoReverseMatch:
        return None


def _sub_path(prefix):
    """A prefix only counts when it is a real sub-path; '' or '/' would match every path."""
    if not prefix or prefix == '/':
        return None
    return str(prefix)


def is_always_allowed(path):
    """Paths a suspended store can still reach: its plan page, dashboard and storefront login, dashboard logout,
    static/media assets and payment callbacks. Everything else is denied."""
    exact = {
        _safe_reverse('dashboard:plan:plan'),
        _safe_reverse('dashboard:login'),
        _safe_reverse('dashboard:logout'),
        resolve_url(settings.LOGIN_URL),
    }
    exact.discard(None)
    if path in exact:
        return True
    prefixes = [_sub_path(settings.STATIC_URL), _sub_path(getattr(settings, 'MEDIA_URL', None)), '/ipn/']
    return any(path.startswith(p) for p in prefixes if p)
