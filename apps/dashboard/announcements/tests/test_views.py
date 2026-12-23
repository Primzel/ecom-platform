import json

from django.urls import reverse
from django_tenants.test.client import TenantClient

from apps.dashboard.announcements.models import AnnouncementBar
from apps.dashboard.announcements.tests.utils import TenantTestCase, make_bar, make_message, make_user, message_payload

PAGE = 'dashboard:announcements:announcement-bar'
DATA = 'dashboard:announcements:announcement-bar-data'


class ViewTestCase(TenantTestCase):
    def setUp(self):
        super().setUp()
        self.client = TenantClient(self.tenant)
        self.staff = make_user('acme-test-staff', staff=True)

    def post_json(self, payload, client=None):
        return (client or self.client).post(reverse(PAGE), data=json.dumps(payload), content_type='application/json')


class AccessTests(ViewTestCase):
    def test_non_staff_and_partner_users_are_denied(self):
        for user in (make_user('acme-test-customer'), make_user('acme-test-partner', partner_dashboard=True)):
            self.client.force_login(user)
            for url in (reverse(PAGE), reverse(DATA)):
                with self.subTest(user=user.username, url=url):
                    self.assertEqual(self.client.get(url).status_code, 403)
            with self.subTest(user=user.username, method='post'):
                self.assertEqual(self.post_json({'version': None}).status_code, 403)
        self.assertIsNone(AnnouncementBar.current())

    def test_anonymous_users_are_sent_to_login(self):
        for url in (reverse(PAGE), reverse(DATA)):
            with self.subTest(url=url):
                self.assertEqual(self.client.get(url).status_code, 302)
        self.assertEqual(self.post_json({'version': None}).status_code, 302)

    def test_csrf_is_enforced(self):
        client = TenantClient(self.tenant, enforce_csrf_checks=True)
        client.force_login(self.staff)
        self.assertEqual(self.post_json({'version': None, 'messages': []}, client=client).status_code, 403)


class PageTests(ViewTestCase):
    def setUp(self):
        super().setUp()
        self.client.force_login(self.staff)

    def test_page_renders(self):
        response = self.client.get(reverse(PAGE))
        self.assertContains(response, 'id="announcement-bar"')
        self.assertContains(response, 'announcements/announcement-bar.js')
        self.assertContains(response, reverse('dashboard:configurable_menu:link-targets'))

    def test_data_round_trip(self):
        response = self.client.get(reverse(DATA))
        self.assertIsNone(response.json()['version'])
        response = self.post_json({'version': None, 'style': 'light',
                                   'messages': [message_payload('ACME-TEST hello')]})
        self.assertEqual(response.status_code, 200)
        data = response.json()
        self.assertEqual(data['style'], 'light')
        self.assertEqual([m['text'] for m in data['messages']], ['ACME-TEST hello'])
        self.assertEqual(self.client.get(reverse(DATA)).json()['version'], data['version'])

    def test_errors(self):
        self.assertEqual(self.client.post(reverse(PAGE), data='not json', content_type='application/json').status_code,
                         400)
        response = self.post_json({'version': None, 'messages': [message_payload('')]})
        self.assertEqual(response.status_code, 400)
        self.assertIn('messages.0.text', response.json()['errors'])

    def test_second_save_from_the_same_version_is_a_conflict(self):
        bar = make_bar()
        make_message(bar, 'ACME-TEST original')
        version = bar.version
        self.assertEqual(self.post_json({'version': version, 'messages': []}).status_code, 200)
        response = self.post_json({'version': version, 'messages': [message_payload('ACME-TEST lost?')]})
        self.assertEqual(response.status_code, 409)
        self.assertFalse(AnnouncementBar.current().messages.exists())

    def test_dashboard_navigation_and_store_settings_link_to_the_page(self):
        response = self.client.get(reverse('dashboard:store_settings:store-settings'))
        self.assertContains(response, reverse(PAGE), count=2)  # menu entry and the preview card link
