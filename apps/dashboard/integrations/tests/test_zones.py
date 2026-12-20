import re

from django.test import RequestFactory, SimpleTestCase
from django.urls import URLResolver, get_resolver, resolve, reverse

from apps.dashboard.integrations import zones


def all_view_names(resolver=None, prefix=''):
    resolver = resolver or get_resolver()
    names = set()
    for pattern in resolver.url_patterns:
        if isinstance(pattern, URLResolver):
            names |= all_view_names(pattern, prefix + (pattern.namespace + ':' if pattern.namespace else ''))
        elif pattern.name:
            names.add(prefix + pattern.name)
    return names


def request_for(path):
    request = RequestFactory().get(path)
    try:
        request.resolver_match = resolve(path)
    except Exception:
        request.resolver_match = None
    return request


class ZoneTests(SimpleTestCase):
    def test_allow_listed_names_exist(self):
        missing = (zones.GENERAL_URL_NAMES | zones.PAYMENT_URL_NAMES | zones.CHECKOUT_URL_NAMES
                   | zones.SENSITIVE_URL_NAMES) - all_view_names()
        self.assertEqual(missing, set())

    def test_zones(self):
        cases = {
            reverse('catalogue:index'): zones.GENERAL,
            reverse('basket:summary'): zones.GENERAL,
            reverse('checkout:shipping-address'): zones.CHECKOUT,
            reverse('checkout:thank-you'): zones.CHECKOUT,
            reverse('customer:login'): zones.CHECKOUT,
            reverse('checkout:payment-details'): zones.PAYMENT,
            reverse('checkout:preview'): zones.PAYMENT,
            '/ipn/acme-test/1/acme-test/': zones.PAYMENT,
            reverse('dashboard:index'): zones.DASHBOARD,
            '/admin/': zones.DASHBOARD,
        }
        for path, expected in cases.items():
            with self.subTest(path=path):
                self.assertEqual(zones.zone_for(request_for(path)), expected)

    def test_unknown_pages_default_to_checkout_and_flatpages_are_general(self):
        request = request_for('/acme-test-no-such-page/')
        self.assertEqual(zones.zone_for(request), zones.CHECKOUT)
        self.assertEqual(zones.zone_for(request, flatpage=True), zones.GENERAL)

    def test_sensitive_names_are_payment_zone(self):
        self.assertTrue(zones.SENSITIVE_URL_NAMES)
        for name in zones.SENSITIVE_URL_NAMES:
            with self.subTest(name=name):
                self.assertEqual(zones.zone_for_name(name), zones.PAYMENT)

    def test_sensitive_pages_resolve_to_payment(self):
        paths = [
            reverse('password-reset-confirm', args=['ACMETESTUID', 'ACME-TEST-TOKEN']),
            reverse('customer:anon-order', args=['ACME-TEST-001', 'ACME-TEST-HASH']),
            reverse('customer:alerts-confirm', args=['ACMETESTKEY']),
            reverse('customer:change-password'),
            reverse('password-reset'),
        ]
        for path in paths:
            with self.subTest(path=path):
                self.assertEqual(zones.zone_for(request_for(path)), zones.PAYMENT)

    def test_unlisted_checkout_names_fail_closed_to_payment(self):
        self.assertEqual(zones.zone_for_name('checkout:acme-test-new-step'), zones.PAYMENT)
        for name in zones.CHECKOUT_URL_NAMES:
            with self.subTest(name=name):
                self.assertEqual(zones.zone_for_name(name), zones.CHECKOUT)
        self.assertEqual(zones.zone_for_name('checkout:shipping-address'), zones.CHECKOUT)
        self.assertEqual(zones.zone_for_name('customer:login'), zones.CHECKOUT)

    def test_stricter(self):
        self.assertEqual(zones.stricter(zones.GENERAL, zones.CHECKOUT), zones.CHECKOUT)
        self.assertEqual(zones.stricter(zones.PAYMENT, zones.GENERAL), zones.PAYMENT)
        self.assertEqual(zones.stricter(zones.CHECKOUT, zones.DASHBOARD), zones.DASHBOARD)
        self.assertEqual(zones.stricter(zones.GENERAL, 'acme-test-unknown'), zones.PAYMENT)

    def test_account_credential_pages_are_sensitive(self):
        self.assertLessEqual({'customer:profile-delete', 'customer:register'}, zones.SENSITIVE_URL_NAMES)
        self.assertEqual(zones.zone_for_name('customer:login'), zones.CHECKOUT)


# Route parameters that carry a secret, a capability, or an identifier third parties must not see in the URL.
CAPABILITY_PARAMS = re.compile(r'<(?:\w+:)?(?:\w*key|\w*token|\w*hash|order_number|uidb64|uid|secret\w*|code)>'
                               r'|\(\?P<(?:\w*key|\w*token|hash|order_number|uidb64|uid|secret\w*|code)>')
# Patterns that may keep such a parameter outside the payment zone, each with the reason. Keep this empty unless a
# page truly has to load third-party tags.
CAPABILITY_ALLOW_LIST = {}


def storefront_routes(resolver=None, prefix='', namespace=''):
    """(route text, view name) for every storefront pattern; dashboard and admin are skipped."""
    resolver = resolver or get_resolver()
    for pattern in resolver.url_patterns:
        route = prefix + str(pattern.pattern)
        if isinstance(pattern, URLResolver):
            if pattern.namespace in ('dashboard', 'admin') or route.lstrip('^').startswith(('dashboard', 'admin')):
                continue
            yield from storefront_routes(pattern, route,
                                         namespace + (pattern.namespace + ':' if pattern.namespace else ''))
        else:
            yield route, (namespace + pattern.name) if pattern.name else None


class CapabilityUrlGuardTests(SimpleTestCase):
    def test_secret_and_order_urls_are_named_payment_pages(self):
        found, offenders = [], []
        for route, name in storefront_routes():
            if not CAPABILITY_PARAMS.search(route) or name in CAPABILITY_ALLOW_LIST:
                continue
            found.append(name)
            if name is None or zones.zone_for_name(name) != zones.PAYMENT:
                offenders.append((name, route))
        self.assertIn('password-reset-confirm', found)  # the walk does see capability routes
        self.assertEqual(offenders, [])

    def test_wishlist_and_order_pages_resolve_to_payment(self):
        paths = [
            reverse('wishlists:detail', args=['ACMETESTKEY']),
            reverse('customer:wishlists-detail', args=['ACMETESTKEY']),
            reverse('customer:wishlists-update', args=['ACMETESTKEY']),
            reverse('customer:order', args=['ACME-TEST-001']),
            reverse('customer:order-line', args=['ACME-TEST-001', 1]),
        ]
        for path in paths:
            with self.subTest(path=path):
                self.assertEqual(zones.zone_for(request_for(path)), zones.PAYMENT)
