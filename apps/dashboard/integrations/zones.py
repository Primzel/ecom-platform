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
PAYMENT_PATH_PREFIXES = ('/ipn/',)


def zone_for(request, flatpage=False):
    path = request.path_info
    admin = admin_root()
    if path.startswith(dashboard_root()) or (admin and path.startswith(admin)):
        return DASHBOARD
    if path.startswith(PAYMENT_PATH_PREFIXES):
        return PAYMENT
    match = getattr(request, 'resolver_match', None)
    name = match.view_name if match else None
    if name in PAYMENT_URL_NAMES:
        return PAYMENT
    if name in GENERAL_URL_NAMES or (match is None and flatpage):
        return GENERAL
    return CHECKOUT
