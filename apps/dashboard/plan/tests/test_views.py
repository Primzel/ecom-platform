import datetime

from django.test import override_settings
from django.urls import reverse
from django_tenants.test.client import TenantClient

from apps.subscriptions.models import TenantSubscription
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
        self.assertNotEqual(anonymous.get(reverse('dashboard:plan:plan')).status_code, 200)
        customer = TenantClient(self.tenant)
        customer.force_login(make_user('acme-test-customer'))
        self.assertNotEqual(customer.get(reverse('dashboard:plan:plan')).status_code, 200)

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
        TenantSubscription.objects.filter(pk=self.sub.pk).update(current_period_end=TODAY - DAY,
                                                                 grace_until=TODAY + 6 * DAY)
        invalidate_tenant(self.tenant)
        self.assertContains(self.client.get(reverse('dashboard:index')), 'Features will be reduced on')
        TenantSubscription.objects.filter(pk=self.sub.pk).update(grace_until=TODAY - DAY)
        invalidate_tenant(self.tenant)
        self.assertContains(self.client.get(reverse('dashboard:index')), 'Your plan has ended')

    def test_nav_shows_lock_for_disabled_feature(self):
        response = self.client.get(reverse('dashboard:index'))
        banners_url = reverse('dashboard:dashboard_banners:banner-list')
        self.assertContains(response, 'data-locked-href="{}"'.format(banners_url))
