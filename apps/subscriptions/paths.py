from django.conf import settings
from django.urls import NoReverseMatch, reverse

# Path prefixes under the dashboard root, as mounted in apps/dashboard/apps.py → entitlement key.
# Anything not listed here is not gated by tiers (staff-only rules still apply).
DASHBOARD_PREFIX_FEATURES = {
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


def dashboard_root():
    return reverse('dashboard:index')


def feature_for_path(path):
    root = dashboard_root()
    if not path.startswith(root):
        return None
    rest = path[len(root):]
    for prefix, key in DASHBOARD_PREFIX_FEATURES.items():
        if rest.startswith(prefix):
            return key
    return None


def _safe_reverse(name):
    try:
        return reverse(name)
    except NoReverseMatch:
        return None


def is_always_allowed(path):
    """Paths a suspended store can still reach: its plan page, dashboard login/logout, assets, payment callbacks."""
    exact = {_safe_reverse('dashboard:plan:plan'), _safe_reverse('dashboard:login'), _safe_reverse('dashboard:logout')}
    if path in exact:
        return True
    prefixes = [p for p in (settings.STATIC_URL, getattr(settings, 'MEDIA_URL', None), '/ipn/') if p]
    return any(path.startswith(p) for p in prefixes)
