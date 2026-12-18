from django.template import Context, Template
from django.test import RequestFactory

from apps.subscriptions.resolver import get_entitlements
from apps.subscriptions.tests.utils import SubscriptionTestCase, make_tier, set_value, subscribe


class BrandingTests(SubscriptionTestCase):
    def render(self):
        request = RequestFactory().get('/')
        request.entitlements = get_entitlements(self.tenant)
        return Template('{% include "subscriptions/powered_by.html" %}').render(Context({'request': request}))

    def test_credit_shown_unless_removed(self):
        tier = make_tier()
        subscribe(self.tenant, tier)
        self.assertIn('Powered by', self.render())
        set_value(tier, 'branding.remove_powered_by', enabled=True)
        self.assertNotIn('Powered by', self.render())
