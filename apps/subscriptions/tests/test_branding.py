from django.template import Context, Template
from django.test import RequestFactory

from apps.subscriptions.resolver import get_entitlements
from apps.subscriptions.tests.utils import SubscriptionTestCase, make_tier, set_value, subscribe


class BrandingTests(SubscriptionTestCase):
    def render(self, with_entitlements=True):
        request = RequestFactory().get('/')
        if with_entitlements:
            request.entitlements = get_entitlements(self.tenant)
        return Template('{% include "subscriptions/powered_by.html" %}').render(Context({'request': request}))

    def test_credit_shown_unless_removed(self):
        tier = make_tier()
        subscribe(self.tenant, tier)
        self.assertIn('Powered by', self.render())
        set_value(tier, 'branding.remove_powered_by', enabled=True)
        self.assertNotIn('Powered by', self.render())

    def test_credit_shown_without_entitlements(self):
        # Deny by default: with no tier context (public schema, pages rendered outside the middleware) the
        # credit cannot have been paid off.
        self.assertIn('Powered by', self.render(with_entitlements=False))

    def test_has_entitlement_denies_without_entitlements(self):
        request = RequestFactory().get('/')
        rendered = Template('{% load subscription_tags %}{{ request|has_entitlement:"dashboard.banners" }}').render(
            Context({'request': request}))
        self.assertEqual(rendered, 'False')
