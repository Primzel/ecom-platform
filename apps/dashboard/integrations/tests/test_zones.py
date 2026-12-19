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
        missing = (zones.GENERAL_URL_NAMES | zones.PAYMENT_URL_NAMES) - all_view_names()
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
