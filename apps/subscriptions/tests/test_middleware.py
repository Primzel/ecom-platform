import datetime

from django.conf import settings
from django.contrib.auth.models import Permission
from django.test import override_settings
from django.shortcuts import resolve_url
from django.urls import reverse
from django_tenants.test.client import TenantClient

from apps.subscriptions import resolver
from apps.subscriptions.models import TenantSubscription
from apps.subscriptions.paths import feature_for_path, is_always_allowed
from apps.subscriptions.tests.utils import (SubscriptionTestCase, make_category, make_tier, make_user, set_value,
                                            subscribe)


class PathTests(SubscriptionTestCase):
    def test_prefix_map(self):
        root = reverse('dashboard:index')
        self.assertEqual(feature_for_path(root + 'offers/'), 'dashboard.offers')
        self.assertEqual(feature_for_path(root + 'ranges/1/'), 'dashboard.offers')
        self.assertEqual(feature_for_path(root + 'banners/'), 'dashboard.banners')
        self.assertIsNone(feature_for_path(root + 'catalogue/'))
        self.assertIsNone(feature_for_path('/offers/'))

    def test_admin_app_map(self):
        admin = reverse('admin:index')
        self.assertEqual(feature_for_path(admin + 'banners/'), 'dashboard.banners')
        self.assertEqual(feature_for_path(admin + 'banners/banner/1/change/'), 'dashboard.banners')
        self.assertEqual(feature_for_path(admin + 'offer/range/'), 'dashboard.offers')
        self.assertIsNone(feature_for_path(admin + 'catalogue/'))
        self.assertIsNone(feature_for_path(admin))

    def test_always_allowed(self):
        for path in ('/static/x.css', '/ipn/stripe/1/2/', resolve_url(settings.LOGIN_URL),
                     reverse('dashboard:logout'), reverse('dashboard:login')):
            self.assertTrue(is_always_allowed(path), path)

    def test_not_always_allowed(self):
        for path in ('/', '/catalogue/', '/dashboard/', '/dashboard/offers/', '/basket/'):
            self.assertFalse(is_always_allowed(path), path)

    @override_settings(MEDIA_URL='/', STATIC_URL='/')
    def test_root_prefixes_are_ignored(self):
        self.assertFalse(is_always_allowed('/catalogue/'))


class MiddlewareTests(SubscriptionTestCase):
    def setUp(self):
        super().setUp()
        # Pages use {% static %}; the S3 manifest storage has no manifest in tests.
        static = override_settings(STORAGES={
            'default': {'BACKEND': 'django.core.files.storage.FileSystemStorage'},
            'staticfiles': {'BACKEND': 'django.contrib.staticfiles.storage.StaticFilesStorage'},
        })
        static.enable()
        self.addCleanup(static.disable)
        self.tier = make_tier()
        set_value(self.tier, 'catalogue.max_categories', limit=1)
        self.sub = subscribe(self.tenant, self.tier)
        self.client = TenantClient(self.tenant)
        self.staff = make_user('acme-test-staff', staff=True)
        self.client.force_login(self.staff)

    def test_disabled_feature_gets_upgrade_page(self):
        response = self.client.get(reverse('dashboard:dashboard_banners:banner-list'))
        self.assertEqual(response.status_code, 403)
        self.assertContains(response, 'Banners editor', status_code=403)

    def test_store_admin_offer_app_is_gated_for_staff(self):
        # The Django admin must not bypass the dashboard's tier gates, even for the store's superuser.
        self.staff.is_superuser = True
        self.staff.save(update_fields=['is_superuser'])
        response = self.client.get(reverse('admin:index') + 'offer/')
        self.assertEqual(response.status_code, 403)
        self.assertContains(response, 'Offers', status_code=403)
        self.assertTemplateUsed(response, 'subscriptions/upgrade.html')

    def test_enabled_feature_passes(self):
        set_value(self.tier, 'dashboard.banners', enabled=True)
        response = self.client.get(reverse('dashboard:dashboard_banners:banner-list'))
        self.assertEqual(response.status_code, 200)

    def test_ungated_dashboard_page_untouched(self):
        self.assertEqual(self.client.get(reverse('dashboard:index')).status_code, 200)

    def test_limit_reached_in_dashboard_redirects_with_message(self):
        make_category('ACME-TEST existing')
        # Oscar 4 dashboard views require the model permissions as well as is_staff.
        self.staff.user_permissions.add(*Permission.objects.filter(
            content_type__app_label='catalogue', codename__endswith='_category'))
        response = self.client.post(reverse('dashboard:catalogue-category-create'),
                                    {'name': 'ACME-TEST new', 'treebeard_position': 'first-child', 'treebeard_ref_node': ''},
                                    HTTP_REFERER='http://tenant.fast-test.com' + reverse('dashboard:index'))
        self.assertEqual(response.status_code, 302)
        self.assertEqual(response['Location'], reverse('dashboard:index'))
        messages = [str(m) for m in response.wsgi_request._messages]
        self.assertTrue(any('limit of 1 categories' in m for m in messages))

    def test_limit_reached_redirects_to_same_host_referer(self):
        make_category('ACME-TEST existing')
        self.staff.user_permissions.add(*Permission.objects.filter(
            content_type__app_label='catalogue', codename__endswith='_category'))
        referer = 'http://{}{}'.format(self.domain.domain, reverse('dashboard:catalogue-category-list'))
        response = self.client.post(reverse('dashboard:catalogue-category-create'),
                                    {'name': 'ACME-TEST new', 'treebeard_position': 'first-child', 'treebeard_ref_node': ''},
                                    HTTP_REFERER=referer)
        self.assertEqual(response.status_code, 302)
        self.assertEqual(response['Location'], referer)

    def test_anonymous_gated_dashboard_page_gets_login_redirect(self):
        anonymous = TenantClient(self.tenant)
        response = anonymous.get(reverse('dashboard:dashboard_banners:banner-list'))
        self.assertEqual(response.status_code, 302)
        self.assertNotContains(response, 'Banners editor', status_code=302)

    def test_anonymous_storefront_on_active_store(self):
        response = TenantClient(self.tenant).get('/')
        self.assertNotIn(response.status_code, (403, 503))

    def test_suspended_store_blocks_storefront_but_keeps_login_and_ipn(self):
        TenantSubscription.objects.filter(pk=self.sub.pk).update(suspended_at=datetime.datetime(2030, 6, 1))
        resolver.invalidate_tenant(self.tenant)
        anonymous = TenantClient(self.tenant)
        self.assertEqual(anonymous.get('/').status_code, 503)
        self.assertNotEqual(anonymous.get(resolve_url(settings.LOGIN_URL)).status_code, 503)
        self.assertNotEqual(anonymous.get('/ipn/acme-test-gateway/1/acme-test-method/').status_code, 503)

    def test_suspended_store(self):
        TenantSubscription.objects.filter(pk=self.sub.pk).update(suspended_at=datetime.datetime(2030, 6, 1))
        resolver.invalidate_tenant(self.tenant)
        anonymous = TenantClient(self.tenant)
        self.assertEqual(anonymous.get('/').status_code, 503)
        response = self.client.get(reverse('dashboard:index'))
        self.assertEqual(response.status_code, 302)
        self.assertEqual(response['Location'], reverse('dashboard:plan:plan'))
