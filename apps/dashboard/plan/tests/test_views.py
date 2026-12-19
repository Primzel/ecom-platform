import datetime
from types import SimpleNamespace

from django.contrib.auth.models import AnonymousUser
from django.http import Http404
from django.template import Context, Template
from django.test import RequestFactory, override_settings
from django.urls import reverse
from django_tenants.test.client import TenantClient
from django_tenants.utils import get_public_schema_name

from apps.dashboard.plan.views import PlanView
from apps.subscriptions import resolver
from apps.subscriptions.models import SubscriptionSettings, TenantSubscription, Tier
from apps.subscriptions.resolver import invalidate_tenant
from apps.subscriptions.tests.utils import (TODAY, SubscriptionTestCase, make_product, make_tier, make_user,
                                            set_value, subscribe)

DAY = datetime.timedelta(days=1)


class PlanPageTests(SubscriptionTestCase):
    def setUp(self):
        super().setUp()
        # Pages use {% static %}; the S3 manifest storage has no manifest in tests.
        static = override_settings(STORAGES={
            'default': {'BACKEND': 'django.core.files.storage.FileSystemStorage'},
            'staticfiles': {'BACKEND': 'django.contrib.staticfiles.storage.StaticFilesStorage'},
        })
        static.enable()
        self.addCleanup(static.disable)
        self.tier = make_tier('acme-test-growth', name='ACME-TEST Growth')
        set_value(self.tier, 'catalogue.max_products', limit=5)
        set_value(self.tier, 'catalogue.max_categories', unlimited=True)
        self.sub = subscribe(self.tenant, self.tier, period_end=TODAY + 60 * DAY)
        self.client = TenantClient(self.tenant)
        self.client.force_login(make_user('acme-test-staff', staff=True))

    def test_staff_only(self):
        anonymous = TenantClient(self.tenant)
        response = anonymous.get(reverse('dashboard:plan:plan'))
        self.assertEqual(response.status_code, 302)
        self.assertIn(reverse('dashboard:login'), response['Location'])
        customer = TenantClient(self.tenant)
        customer.force_login(make_user('acme-test-customer'))
        self.assertEqual(customer.get(reverse('dashboard:plan:plan')).status_code, 403)

    def test_shows_tier_usage_and_locks(self):
        for n in range(4):
            make_product('ACME-TEST {}'.format(n))
        response = self.client.get(reverse('dashboard:plan:plan'))
        self.assertContains(response, 'ACME-TEST Growth')
        self.assertContains(response, '4 / 5')
        self.assertContains(response, 'Unlimited')
        self.assertContains(response, 'fa-lock')  # banners editor is locked on this tier
        self.assertContains(response, 'of 5 products')  # 80% banner

    def test_grace_and_expired_banners(self):
        Tier.objects.filter(is_fallback=True).update(is_fallback=False)
        make_tier('acme-test-fallback', name='ACME-TEST Fallback', is_fallback=True)
        TenantSubscription.objects.filter(pk=self.sub.pk).update(current_period_end=TODAY - DAY,
                                                                 grace_until=TODAY + 6 * DAY)
        invalidate_tenant(self.tenant)
        self.assertContains(self.client.get(reverse('dashboard:index')), 'Features will be reduced on')
        TenantSubscription.objects.filter(pk=self.sub.pk).update(grace_until=TODAY - DAY)
        invalidate_tenant(self.tenant)
        self.assertContains(self.client.get(reverse('dashboard:index')), 'Your plan has expired; you are on the ACME-TEST Fallback plan.')

    def test_nav_shows_lock_for_disabled_feature(self):
        response = self.client.get(reverse('dashboard:index'))
        banners_url = reverse('dashboard:dashboard_banners:banner-list')
        self.assertContains(response, 'data-locked-href="{}"'.format(banners_url))

    def test_trial_banner(self):
        Tier.objects.filter(pk=self.tier.pk).update(is_trial=True)
        invalidate_tenant(self.tenant)
        response = self.client.get(reverse('dashboard:index'))
        self.assertContains(response, 'You are on a free trial of the ACME-TEST Growth plan until')

    def test_plan_ends_banner_inside_and_outside_alert_window(self):
        days = SubscriptionSettings.load().alert_days_before_end
        TenantSubscription.objects.filter(pk=self.sub.pk).update(current_period_end=TODAY + days * DAY)
        invalidate_tenant(self.tenant)
        self.assertContains(self.client.get(reverse('dashboard:index')),
                            'Your plan ends in {} days (on'.format(days))
        TenantSubscription.objects.filter(pk=self.sub.pk).update(current_period_end=TODAY + (days + 1) * DAY)
        invalidate_tenant(self.tenant)
        self.assertNotContains(self.client.get(reverse('dashboard:index')), 'Your plan ends in')

    def test_suspended_staff_redirected_to_plan_page_with_message(self):
        TenantSubscription.objects.filter(pk=self.sub.pk).update(suspended_at=datetime.datetime(2030, 6, 1))
        invalidate_tenant(self.tenant)
        plan_url = reverse('dashboard:plan:plan')
        response = self.client.get(reverse('dashboard:index'))
        self.assertEqual(response.status_code, 302)
        self.assertEqual(response['Location'], plan_url)
        page = self.client.get(plan_url)
        self.assertContains(page, 'Your store is suspended. Contact support to restore it.')
        self.assertNotContains(page, 'of 0')
        self.assertNotContains(page, '/ 0')

    def test_banner_renders_once_on_plan_page(self):
        for n in range(4):
            make_product('ACME-TEST {}'.format(n))
        self.assertContains(self.client.get(reverse('dashboard:plan:plan')), 'of 5 products', count=1)

    def test_public_schema_is_404(self):
        request = RequestFactory().get('/dashboard/plan/')
        request.tenant = SimpleNamespace(schema_name=get_public_schema_name())
        with self.assertRaises(Http404):
            PlanView.as_view()(request)


class SubscriptionTagTests(SubscriptionTestCase):
    def setUp(self):
        super().setUp()
        tier = make_tier('acme-test-basic')
        subscribe(self.tenant, tier, period_end=TODAY + DAY)  # inside the alert window: a banner would show
        invalidate_tenant(self.tenant)
        self.entitlements = resolver.get_entitlements(self.tenant)
        self.banners_url = reverse('dashboard:dashboard_banners:banner-list')

    def request(self, user, entitlements=True):
        request = RequestFactory().get('/')
        request.user = user
        request.tenant = self.tenant
        if entitlements:
            request.entitlements = self.entitlements
        return request

    def render_banner(self, request):
        return Template('{% load subscription_tags %}{% plan_banner %}').render(Context({'request': request})).strip()

    def test_plan_banner_for_staff_only(self):
        staff = make_user('acme-test-staff', staff=True)
        self.assertIn('Your plan ends in', self.render_banner(self.request(staff)))
        self.assertEqual(self.render_banner(self.request(AnonymousUser())), '')
        self.assertEqual(self.render_banner(self.request(make_user('acme-test-customer'))), '')

    def test_plan_banner_without_entitlements(self):
        staff = make_user('acme-test-staff', staff=True)
        self.assertEqual(self.render_banner(self.request(staff, entitlements=False)), '')

    def test_feature_locked(self):
        # The banners editor is gated and not enabled on this tier.
        staff = make_user('acme-test-staff', staff=True)
        locked = Template('{% load subscription_tags %}{% if url|feature_locked:request %}LOCKED{% endif %}')

        def render(request):
            return locked.render(Context({'url': self.banners_url, 'request': request})).strip()

        self.assertEqual(render(self.request(staff)), 'LOCKED')
        self.assertEqual(render(self.request(AnonymousUser())), '')
        self.assertEqual(render(self.request(make_user('acme-test-customer'))), '')
        self.assertEqual(render(self.request(staff, entitlements=False)), '')
