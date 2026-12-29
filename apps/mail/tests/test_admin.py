"""Platform admin page for the default mail server (AC-3, AC-6, IA-5, AU-12). All data is obviously fake.

Requests go through the admin URLs (resolve -> admin_site.admin_view), so the admin login gate and the ModelAdmin
permission checks run as they do in production. No real DNS or SMTP.
"""
from unittest import mock

from django.contrib.admin.sites import site
from django.contrib.auth import get_user_model
from django.contrib.messages import get_messages
from django.contrib.messages.storage.fallback import FallbackStorage
from django.core.cache import cache
from django.core.exceptions import PermissionDenied
from django.db import connection
from django.http import Http404, HttpResponseNotFound
from django.test import RequestFactory
from django.urls import resolve, reverse

from apps.mail import backends
from apps.mail.models import PlatformMailSettings
from apps.mail.tests.helpers import PUBLIC_ADDRESS, SECRET, TenantTestCase, infos, override, platform_row

PLATFORM_HOST = 'platform.example.test'
STORE_HOST = 'shop.example.test'
FORM = {'enabled': 'on', 'host': 'relay.example.test', 'port': '587', 'security': 'starttls',
        'username': 'acme-test-platform', 'password': '', 'default_from_email': 'platform@example.test',
        '_save': 'Save'}


class AdminTestCase(TenantTestCase):
    def setUp(self):
        super().setUp()
        cache.clear()
        override(self, PLATFORM_ADMIN_HOSTS=[PLATFORM_HOST], ALLOWED_HOSTS=[PLATFORM_HOST, STORE_HOST],
                 EMAIL_BACKEND='django.core.mail.backends.locmem.EmailBackend', EMAIL_HOST='localhost',
                 STORAGES={'default': {'BACKEND': 'django.core.files.storage.FileSystemStorage'},
                           'staticfiles': {'BACKEND': 'django.contrib.staticfiles.storage.StaticFilesStorage'}})
        getaddrinfo = mock.patch('apps.mail.guards.socket.getaddrinfo', return_value=infos('10.0.0.5'))
        self.getaddrinfo = getaddrinfo.start()
        self.addCleanup(getaddrinfo.stop)
        self.store_superuser = self.make_user('acme-test-store-root', superuser=True)  # on the store schema
        connection.set_schema_to_public()
        self.addCleanup(connection.set_tenant, self.tenant)
        self.root = self.make_user('acme-test-platform-root', superuser=True)
        self.plain_staff = self.make_user('acme-test-plain-staff')
        self.factory = RequestFactory()

    def make_user(self, username, superuser=False, staff=True, active=True):
        user = get_user_model().objects.create_user(username=username, email=f'{username}@example.test',
                                                    password=None)
        user.is_staff, user.is_superuser, user.is_active = staff, superuser, active
        user.save()
        return user

    def url(self, name, *args):
        return reverse(f'admin:mail_platformmailsettings_{name}', args=args)

    def call(self, path, user, method='get', data=None, host=PLATFORM_HOST):
        request = getattr(self.factory, method)(path, data or {}, HTTP_HOST=host)
        request.user = user
        request.session = {}
        request._messages = FallbackStorage(request)
        request._dont_enforce_csrf_checks = True
        match = resolve(path)
        try:
            response = match.func(request, *match.args, **match.kwargs)
        except Http404:
            response = HttpResponseNotFound()
        if hasattr(response, 'render'):
            response.render()
        response.wsgi_request = request
        return response

    def messages(self, response):
        return [str(message) for message in get_messages(response.wsgi_request)]

    def model_admin(self):
        return site._registry[PlatformMailSettings]


class AccessTests(AdminTestCase):
    def assert_no_access(self, user, host=PLATFORM_HOST):
        row = platform_row()
        request = self.factory.get('/admin/', HTTP_HOST=host)
        request.user = user
        model_admin = self.model_admin()
        for check in (model_admin.has_module_permission, model_admin.has_view_permission,
                      model_admin.has_change_permission, model_admin.has_add_permission,
                      model_admin.has_delete_permission):
            self.assertFalse(check(request))
        for path, method in ((self.url('changelist'), 'get'), (self.url('change', row.pk), 'get'),
                             (self.url('change', row.pk), 'post'), (self.url('test_email', row.pk), 'post')):
            with self.subTest(path=path, method=method):
                try:
                    response = self.call(path, user, method, {**FORM, 'host': 'evil.example.test'}, host=host)
                except PermissionDenied:
                    continue
                self.assertIn(response.status_code, (302, 403, 404))
        self.assertEqual(PlatformMailSettings.current().host, 'relay.example.test')

    def test_plain_staff_refused(self):
        self.assert_no_access(self.plain_staff)

    def test_inactive_superuser_refused(self):
        self.assert_no_access(self.make_user('acme-test-inactive-root', superuser=True, active=False))

    def test_superuser_off_the_platform_host_refused(self):
        self.assert_no_access(self.root, host=STORE_HOST)

    def test_store_schema_refused(self):
        connection.set_tenant(self.tenant)
        self.assert_no_access(self.store_superuser)

    def test_superuser_sees_the_page(self):
        request = self.factory.get('/admin/', HTTP_HOST=PLATFORM_HOST)
        request.user = self.root
        self.assertTrue(self.model_admin().has_module_permission(request))
        self.assertTrue(self.model_admin().has_add_permission(request))
        self.assertEqual(self.call(self.url('add'), self.root).status_code, 200)
        row = platform_row()
        self.assertFalse(self.model_admin().has_add_permission(request))
        self.assertFalse(self.model_admin().has_delete_permission(request, row))
        response = self.call(self.url('changelist'), self.root)
        self.assertEqual((response.status_code, response['Location']), (302, self.url('change', row.pk)))
        response = self.call(self.url('change', row.pk), self.root)
        self.assertEqual(response.status_code, 200)
        html = response.content.decode()
        self.assertNotIn(SECRET, html)
        self.assertIn('type="password"', html)
        self.assertIn(self.url('test_email', row.pk), html)


class EditTests(AdminTestCase):
    def post(self, **changes):
        row = PlatformMailSettings.current()
        path = self.url('change', row.pk) if row else self.url('add')
        return self.call(path, self.root, 'post', {**FORM, **changes})

    def test_create_with_a_private_relay(self):
        with self.assertLogs('primzel.audit', 'INFO') as logs:
            response = self.post(password=SECRET)
        self.assertEqual(response.status_code, 302)
        row = PlatformMailSettings.current()
        self.assertEqual((row.pk, row.host, row.password, row.version), (1, 'relay.example.test', SECRET, 1))
        line = '\n'.join(logs.output)
        self.assertIn('mail_audit action=saved scope=platform', line)
        self.assertIn('password', line)
        for value in (SECRET, 'relay.example.test', 'acme-test-platform', 'platform@example.test'):
            self.assertNotIn(value, line)

    def test_blank_password_keeps_it_and_clear_removes_it(self):
        platform_row()
        self.assertEqual(self.post(username='acme-test-other').status_code, 302)
        row = PlatformMailSettings.current()
        self.assertEqual((row.username, row.password, row.version), ('acme-test-other', SECRET, 2))
        with self.assertLogs('primzel.audit', 'INFO') as logs:
            self.assertEqual(self.post(username='acme-test-other', clear_password='on').status_code, 302)
        self.assertEqual(PlatformMailSettings.current().password, '')
        self.assertIn('action=password_cleared', '\n'.join(logs.output))

    def test_checks(self):
        for changes, field in (({'port': '6379'}, 'port'), ({'security': 'none'}, 'security'),
                               ({'host': 'relay.example.test:25'}, 'host')):
            with self.subTest(changes=changes):
                response = self.post(password=SECRET, **changes)
                self.assertEqual(response.status_code, 200)
                self.assertIn(field, response.context_data['adminform'].form.errors)
        self.getaddrinfo.side_effect = OSError('ACME-TEST')
        response = self.post(password=SECRET)
        self.assertIn('host', response.context_data['adminform'].form.errors)
        self.assertFalse(PlatformMailSettings.objects.exists())

    def test_disabled_needs_no_host(self):
        self.assertEqual(self.post(enabled='', host='', port='587').status_code, 302)
        self.getaddrinfo.assert_not_called()

    def test_service_rechecks_access(self):
        row = platform_row()
        request = self.factory.post('/admin/', HTTP_HOST=STORE_HOST)
        request.user = self.root
        with self.assertRaises(PermissionDenied):
            self.model_admin().save_model(request, row, None, True)


class TestEmailTests(AdminTestCase):
    def setUp(self):
        super().setUp()
        self.row = platform_row()

    def send(self, method='post', user=None):
        return self.call(self.url('test_email', self.row.pk), user or self.root, method)

    def test_sends_to_the_admin_through_the_saved_server(self):
        with mock.patch.object(backends, 'PinnedSMTP') as smtp, self.assertLogs('primzel.audit', 'INFO') as logs:
            response = self.send()
        self.assertEqual((response.status_code, response['Location']), (302, self.url('change', self.row.pk)))
        self.assertEqual(smtp.call_args.args, ('relay.example.test', 587))
        self.assertEqual(smtp.call_args.kwargs['address'], '10.0.0.5')
        from_email, recipients, _body = smtp.return_value.sendmail.call_args.args
        self.assertEqual((from_email, recipients), ('platform@example.test', [self.root.email]))
        self.assertIn('mail_audit action=test_sent scope=platform', '\n'.join(logs.output))
        self.assertNotIn(self.root.email, '\n'.join(logs.output))

    def test_one_a_minute(self):
        with mock.patch.object(backends, 'PinnedSMTP') as smtp:
            self.send()
            response = self.send()
        self.assertEqual(smtp.call_count, 1)
        self.assertTrue(any('wait' in message for message in self.messages(response)))

    def test_failure_is_logged_by_class_only(self):
        with mock.patch.object(backends, 'PinnedSMTP', side_effect=OSError('550 no relay for root@example.test')), \
                self.assertLogs('primzel.audit', 'WARNING') as logs:
            response = self.send()
        line = '\n'.join(logs.output)
        self.assertIn('action=test_failed scope=platform', line)
        self.assertIn('result=OSError', line)
        self.assertNotIn('example.test', line)
        self.assertFalse(any('550' in message for message in self.messages(response)))

    def test_post_only(self):
        with mock.patch.object(backends, 'PinnedSMTP') as smtp:
            self.assertEqual(self.send(method='get').status_code, 405)
        smtp.assert_not_called()

    def test_needs_an_address(self):
        self.root.email = ''
        self.root.save()
        with mock.patch.object(backends, 'PinnedSMTP') as smtp:
            self.send()
        smtp.assert_not_called()
