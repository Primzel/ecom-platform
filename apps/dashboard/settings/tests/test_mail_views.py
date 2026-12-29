"""Store settings: the Email server endpoint and panel. No real DNS or SMTP."""
import json
from unittest import mock

from django.core import mail
from django.core.cache import cache
from django.urls import reverse
from django_tenants.test.client import TenantClient

from apps.dashboard.settings.models import StoreMailSettings
from apps.dashboard.settings.tests.test_mail_services import VALID, grant
from apps.dashboard.settings.tests.utils import TenantTestCase, make_setting, make_user
from apps.mail import backends
from apps.mail.tests.helpers import HOST, PUBLIC_ADDRESS, SECRET, infos, override, store_row

NS = 'dashboard:store_settings:'
URL = NS + 'store-settings-mail'


class MailViewTestCase(TenantTestCase):
    def setUp(self):
        super().setUp()
        cache.clear()
        getaddrinfo = mock.patch('apps.mail.guards.socket.getaddrinfo', return_value=infos(PUBLIC_ADDRESS))
        self.getaddrinfo = getaddrinfo.start()
        self.addCleanup(getaddrinfo.stop)
        public = mock.patch('apps.mail.guards._is_public', side_effect=lambda ip: str(ip).startswith('198.51.100.'))
        public.start()
        self.addCleanup(public.stop)
        self.client = TenantClient(self.tenant)
        self.manager = grant(make_user('acme-test-mail-manager', staff=True))
        self.staff = make_user('acme-test-staff', staff=True)

    def post(self, payload, client=None):
        return (client or self.client).post(reverse(URL), data=json.dumps(payload), content_type='application/json')


class AccessTests(MailViewTestCase):
    def test_plain_staff_and_customers_are_refused(self):
        store_row()
        for user in (self.staff, make_user('acme-test-customer'), grant(make_user('acme-test-customer-perm'))):
            self.client.force_login(user)
            with self.subTest(user=user.username):
                self.assertEqual(self.client.get(reverse(URL)).status_code, 403)
                self.assertEqual(self.post({**VALID, 'version': 1, 'host': 'other.example.test'}).status_code, 403)
        self.assertEqual(StoreMailSettings.current().host, HOST)

    def test_anonymous_is_sent_to_login(self):
        self.assertEqual(self.client.get(reverse(URL)).status_code, 302)
        self.assertIn(self.post(VALID).status_code, (302, 403))
        self.assertFalse(StoreMailSettings.objects.exists())

    def test_csrf_is_enforced(self):
        client = TenantClient(self.tenant, enforce_csrf_checks=True)
        client.force_login(self.manager)
        self.assertEqual(self.post(VALID, client=client).status_code, 403)
        self.assertFalse(StoreMailSettings.objects.exists())


class ApiTests(MailViewTestCase):
    def setUp(self):
        super().setUp()
        self.client.force_login(self.manager)

    def test_get_never_returns_the_password(self):
        store_row()
        response = self.client.get(reverse(URL))
        self.assertEqual(response.status_code, 200)
        data = response.json()
        self.assertNotIn('password', data)
        self.assertTrue(data['password_set'])
        self.assertNotIn(SECRET, response.content.decode())

    def test_post_saves(self):
        response = self.post(VALID)
        self.assertEqual(response.status_code, 200)
        self.assertEqual(response.json()['version'], 1)
        self.assertNotIn(SECRET, response.content.decode())
        self.assertEqual(StoreMailSettings.current().password, SECRET)

    def test_errors(self):
        self.assertEqual(self.post({**VALID, 'port': 6379}).status_code, 400)
        self.getaddrinfo.return_value = infos('10.0.0.5')
        response = self.post(VALID)
        self.assertEqual(response.status_code, 400)
        self.assertIn('host', response.json()['errors'])
        self.assertNotIn(HOST, response.content.decode())
        store_row()
        self.assertEqual(self.post({**VALID, 'version': 9, 'enabled': False}).status_code, 409)


class PageTests(MailViewTestCase):
    def test_panel_only_for_mail_managers(self):
        store_row()
        self.client.force_login(self.staff)
        response = self.client.get(reverse(NS + 'store-settings'))
        self.assertNotContains(response, 'data-role="mail"')
        self.assertNotContains(response, reverse(URL))
        self.client.force_login(self.manager)
        response = self.client.get(reverse(NS + 'store-settings'))
        self.assertContains(response, 'data-role="mail"')
        self.assertContains(response, reverse(URL))
        self.assertContains(response, 'autocomplete="new-password"')
        self.assertNotContains(response, SECRET)


class TestEmailThroughTheBackendTests(MailViewTestCase):
    """The existing Send test email button now goes through TenantMailBackend and the store's saved server."""

    def setUp(self):
        super().setUp()
        override(self, EMAIL_BACKEND='apps.mail.backends.TenantMailBackend', EMAIL_HOST='localhost')
        self.client.force_login(self.staff)
        make_setting(store_from_email='shop@example.test')

    def test_sends_through_the_store_server(self):
        store_row()
        with mock.patch.object(backends, 'PinnedSMTP') as smtp, self.assertLogs('primzel.audit', 'INFO') as logs:
            response = self.client.post(reverse(NS + 'store-settings-test-email'), data='{}',
                                        content_type='application/json')
        self.assertEqual(response.status_code, 200)
        self.assertEqual(smtp.call_args.kwargs['address'], PUBLIC_ADDRESS)
        self.assertEqual(smtp.call_args.args, (HOST, 587))
        smtp.return_value.sendmail.assert_called_once()
        self.assertIn('mail_audit action=test_sent scope=store', '\n'.join(logs.output))
        self.assertEqual(len(mail.outbox), 0)

    def test_refused_server_is_a_plain_error(self):
        store_row()
        self.getaddrinfo.return_value = infos('127.0.0.1')
        with self.assertLogs('primzel.audit', 'WARNING') as logs:
            response = self.client.post(reverse(NS + 'store-settings-test-email'), data='{}',
                                        content_type='application/json')
        self.assertEqual(response.status_code, 400)
        output = '\n'.join(logs.output)
        self.assertIn('result=private', output)
        self.assertIn('action=test_failed', output)
        self.assertIn('result=MailHostRefused', output)
        self.assertNotIn(HOST, output)
        self.assertNotIn('127.0.0.1', response.content.decode())
