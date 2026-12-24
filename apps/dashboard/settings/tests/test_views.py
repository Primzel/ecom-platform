import json
import time

from django.contrib import admin
from django.core import mail
from django.core.cache import cache
from django.test import RequestFactory
from django.urls import reverse
from django_tenants.test.client import TenantClient
from oscar.apps.dashboard.menu import get_nodes

from apps.dashboard.settings.models import Setting
from apps.dashboard.settings.tests.utils import TenantTestCase, image_file, make_setting, make_user

NS = 'dashboard:store_settings:'


class ViewTestCase(TenantTestCase):
    def setUp(self):
        super().setUp()
        cache.clear()
        self.client = TenantClient(self.tenant)
        self.staff = make_user('acme-test-staff', staff=True)

    def post_json(self, name, payload, client=None):
        return (client or self.client).post(reverse(NS + name), data=json.dumps(payload),
                                            content_type='application/json')


class AccessTests(ViewTestCase):
    GETS = ['store-settings', 'store-settings-data']
    POSTS = ['store-settings', 'store-settings-logo', 'store-settings-test-email']

    def test_non_staff_and_partner_dashboard_users_are_denied(self):
        make_setting()
        for user in (make_user('acme-test-customer'), make_user('acme-test-partner', partner_dashboard=True)):
            self.client.force_login(user)
            for name in self.GETS:
                with self.subTest(user=user.username, get=name):
                    self.assertEqual(self.client.get(reverse(NS + name)).status_code, 403)
            for name in self.POSTS:
                with self.subTest(user=user.username, post=name):
                    self.assertEqual(self.post_json(name, {}).status_code, 403)
        self.assertEqual(len(mail.outbox), 0)

    def test_anonymous_users_are_sent_to_login(self):
        for name in self.GETS:
            with self.subTest(name=name):
                self.assertEqual(self.client.get(reverse(NS + name)).status_code, 302)

    def test_csrf_is_enforced(self):
        client = TenantClient(self.tenant, enforce_csrf_checks=True)
        client.force_login(self.staff)
        response = self.post_json('store-settings', {'version': None, 'store_name': 'ACME-TEST'}, client=client)
        self.assertEqual(response.status_code, 403)
        self.assertFalse(Setting.objects.exists())


class NavigationTests(ViewTestCase):
    def settings_children(self, user):
        for node in get_nodes(user):
            if str(node.label) == 'Settings':
                return [child.url_name for child in node.children]
        return []

    def test_store_settings_and_footer_come_first_under_settings_for_staff(self):
        self.assertEqual(self.settings_children(self.staff)[:3],
                         [NS + 'store-settings', NS + 'store-settings-footer',
                          'dashboard:dashboard_banners:banner-list'])

    def test_partner_dashboard_users_do_not_see_it(self):
        partner = make_user('acme-test-partner', partner_dashboard=True)
        self.assertNotIn(NS + 'store-settings', self.settings_children(partner))


class PageTests(ViewTestCase):
    def setUp(self):
        super().setUp()
        self.client.force_login(self.staff)

    def test_page_wires_urls_and_strings(self):
        response = self.client.get(reverse(NS + 'store-settings'))
        self.assertContains(response, 'id="store-settings"')
        for name in ('store-settings', 'store-settings-data', 'store-settings-logo', 'store-settings-test-email'):
            self.assertContains(response, reverse(NS + name))
        self.assertContains(response, 'id="store-settings-strings"')
        self.assertContains(response, 'data-size="100x100"')
        self.assertContains(response, 'store-settings.js')

    def test_page_renders_for_a_store_without_a_logo(self):
        make_setting()
        self.assertEqual(self.client.get(reverse(NS + 'store-settings')).status_code, 200)

    def test_data_before_and_after_the_first_save(self):
        self.assertIsNone(self.client.get(reverse(NS + 'store-settings-data')).json()['version'])
        make_setting()
        self.assertEqual(self.client.get(reverse(NS + 'store-settings-data')).json()['store_name'],
                         'ACME-TEST Store')


class SaveTests(ViewTestCase):
    def setUp(self):
        super().setUp()
        self.client.force_login(self.staff)

    def test_create_then_update(self):
        response = self.post_json('store-settings', {'version': None, 'store_name': 'ACME-TEST Store'})
        self.assertEqual(response.status_code, 200)
        version = response.json()['version']
        self.assertTrue(version)
        time.sleep(0.001)
        response = self.post_json('store-settings', {'version': version, 'tagline': 'ACME-TEST Tagline'})
        self.assertEqual(response.status_code, 200)
        self.assertEqual(response.json()['tagline'], 'ACME-TEST Tagline')
        self.assertNotEqual(response.json()['version'], version)

    def test_stale_version_is_409(self):
        make_setting()
        response = self.post_json('store-settings', {'version': '2000-01-01T00:00:00', 'tagline': 'ACME-TEST'})
        self.assertEqual(response.status_code, 409)
        self.assertIn('__all__', response.json()['errors'])

    def test_invalid_data_is_400_with_field_errors(self):
        setting = make_setting()
        response = self.post_json('store-settings', {'version': setting.version, 'logo_size': '0x0'})
        self.assertEqual(response.status_code, 400)
        self.assertIn('logo_size', response.json()['errors'])

    def test_invalid_json_is_400(self):
        response = self.client.post(reverse(NS + 'store-settings'), data='not json',
                                    content_type='application/json')
        self.assertEqual(response.status_code, 400)


class LogoTests(ViewTestCase):
    def setUp(self):
        super().setUp()
        self.client.force_login(self.staff)

    def test_upload_and_remove(self):
        setting = make_setting()
        response = self.client.post(reverse(NS + 'store-settings-logo'),
                                    {'version': setting.version, 'file': image_file()})
        self.assertEqual(response.status_code, 200)
        self.assertTrue(response.json()['logo_url'])
        response = self.client.post(reverse(NS + 'store-settings-logo'),
                                    {'version': response.json()['version'], 'remove': '1'})
        self.assertEqual(response.status_code, 200)
        self.assertIsNone(response.json()['logo_url'])

    def test_needs_a_file_or_remove(self):
        setting = make_setting()
        response = self.client.post(reverse(NS + 'store-settings-logo'), {'version': setting.version})
        self.assertEqual(response.status_code, 400)

    def test_before_first_save_is_400(self):
        response = self.client.post(reverse(NS + 'store-settings-logo'), {'file': image_file()})
        self.assertEqual(response.status_code, 400)


class TestEmailTests(ViewTestCase):
    def setUp(self):
        super().setUp()
        self.client.force_login(self.staff)

    def test_sends_once_then_429(self):
        make_setting()
        response = self.post_json('store-settings-test-email', {})
        self.assertEqual(response.status_code, 200)
        self.assertEqual(response.json()['sent_to'], self.staff.email)
        response = self.post_json('store-settings-test-email', {})
        self.assertEqual(response.status_code, 429)
        self.assertEqual(len(mail.outbox), 1)

    def test_recipient_in_the_request_is_ignored(self):
        make_setting()
        self.post_json('store-settings-test-email', {'to': 'someone-else@example.test'})
        self.assertEqual(mail.outbox[0].to, [self.staff.email])


class AdminTests(ViewTestCase):
    def test_admin_is_read_only(self):
        """Every change goes through the dashboard page, which validates, checks the version and audits it."""
        model_admin = admin.site._registry[Setting]
        request = RequestFactory().get('/admin/')
        request.user = make_user('acme-test-superuser', staff=True)
        request.user.is_superuser = True
        request.user.save()
        self.assertFalse(model_admin.has_add_permission(request))
        setting = make_setting()
        self.assertTrue(model_admin.has_view_permission(request, setting))
        self.assertFalse(model_admin.has_add_permission(request))
        self.assertFalse(model_admin.has_change_permission(request, setting))
        self.assertFalse(model_admin.has_delete_permission(request, setting))
