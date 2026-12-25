"""Which kind of page a request is, and so which tags may run on it."""
GENERAL = 'general'      # catalogue, basket, CMS pages: catalog tags and custom scripts
CHECKOUT = 'checkout'    # checkout steps, account, login: catalog tags only
PAYMENT = 'payment'      # payment forms and gateway callbacks: nothing
DASHBOARD = 'dashboard'  # dashboard and admin: nothing, and no CSP header

from apps.subscriptions.paths import admin_root, dashboard_root  # noqa: E402

# Allow-lists. A page not listed here is treated as CHECKOUT (catalog tags only): restrictive by default.
GENERAL_URL_NAMES = frozenset({
    'home', 'catalogue:index', 'catalogue:detail', 'catalogue:category', 'catalogue:range', 'basket:summary',
    'search:search', 'offer:list', 'offer:detail',
})
PAYMENT_URL_NAMES = frozenset({'checkout:payment-method', 'checkout:payment-details', 'checkout:preview'})
# Explicit checkout steps. Any other name in the checkout namespace fails closed to PAYMENT.
CHECKOUT_URL_NAMES = frozenset({
    'checkout:index', 'checkout:shipping-address', 'checkout:shipping-method', 'checkout:thank-you',
    'checkout:user-address-update', 'checkout:user-address-delete',
})
# Pages whose URL carries a secret or capability token (wishlist keys, reset tokens, order hashes) or the order
# number, plus password reset/change and account credential pages: no third-party scripts (treated as PAYMENT).
# test_zones.CapabilityUrlGuardTests fails if a storefront route with such a parameter is missing here.
SENSITIVE_URL_NAMES = frozenset({
    'password-reset-confirm', 'password-reset', 'customer:anon-order', 'customer:alerts-confirm',
    'customer:alerts-cancel-by-key', 'customer:change-password', 'customer:profile-delete', 'customer:register',
    'customer:order', 'customer:order-line',
    'wishlists:detail', 'customer:wishlists-detail', 'customer:wishlists-update', 'customer:wishlists-delete',
    'customer:wishlists-add-product', 'customer:wishlists-remove-product',
    'customer:wishlists-move-product-to-another',
})
PAYMENT_PATH_PREFIXES = ('/ipn/',)
# Strictest first. An unknown zone ranks as PAYMENT.
_STRICTNESS = (DASHBOARD, PAYMENT, CHECKOUT, GENERAL)


def stricter(first, second):
    first, second = (zone if zone in _STRICTNESS else PAYMENT for zone in (first, second))
    return first if _STRICTNESS.index(first) <= _STRICTNESS.index(second) else second


def zone_for_name(name):
    if name in SENSITIVE_URL_NAMES or name in PAYMENT_URL_NAMES:
        return PAYMENT
    if name in GENERAL_URL_NAMES:
        return GENERAL
    if name and name.startswith('checkout:') and name not in CHECKOUT_URL_NAMES:
        return PAYMENT
    return CHECKOUT


def is_dashboard_path(path):
    """True for dashboard and admin paths: the DASHBOARD zone. Also used by apps.themes.resolver, which never applies a
    store-tier theme (pin, preview or sandbox) there, so the two classifications can't drift."""
    admin = admin_root()
    return path.startswith(dashboard_root()) or bool(admin and path.startswith(admin))


_ON_DASHBOARD_ATTR = '_integrations_on_dashboard'


def request_on_dashboard(request):
    """is_dashboard_path(request.path_info), worked out once per request (two reverse() calls) and kept on it: the
    theme resolver and the CSP middleware both ask. Keyed by the path, so a changed path_info is asked again."""
    path = request.path_info
    cached = getattr(request, _ON_DASHBOARD_ATTR, None)
    if cached is not None and cached[0] == path:
        return cached[1]
    answer = is_dashboard_path(path)
    setattr(request, _ON_DASHBOARD_ATTR, (path, answer))
    return answer


def zone_for(request, flatpage=False):
    path = request.path_info
    if request_on_dashboard(request):
        return DASHBOARD
    if path.startswith(PAYMENT_PATH_PREFIXES):
        return PAYMENT
    match = getattr(request, 'resolver_match', None)
    name = match.view_name if match else None
    if match is None and flatpage:
        return GENERAL
    return zone_for_name(name)
