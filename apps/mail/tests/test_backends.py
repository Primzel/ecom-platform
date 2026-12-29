"""TenantMailBackend. No real network: getaddrinfo, _is_public and the SMTP classes are patched."""
import smtplib
import ssl
from unittest import mock

from django.core import mail
from django.core.mail import EmailMessage
from django.test import override_settings

from apps.mail import backends
from apps.mail.guards import CONNECT_TIMEOUT, MailHostRefused
from apps.mail.resolver import MailNotConfigured
from apps.mail.tests.helpers import (HOST, PUBLIC_ADDRESS, SECRET, TenantTestCase, infos, override, platform_row,
                                     store_row)

BACKEND = 'apps.mail.backends.TenantMailBackend'
NO_ENV = {'EMAIL_HOST': 'localhost', 'EMAIL_HOST_USER': '', 'EMAIL_HOST_PASSWORD': '', 'EMAIL_USE_TLS': False,
          'EMAIL_USE_SSL': False, 'EMAIL_BACKEND': BACKEND, 'DEFAULT_FROM_EMAIL': 'webmaster@localhost'}


def message(from_email=None):
    return EmailMessage('ACME-TEST subject', 'ACME-TEST body', from_email, ['customer@example.test'])


class FakeSMTP:
    """Records what the backend asks of the connection class."""
    instances = []

    def __init__(self, host, port, **kwargs):
        self.host, self.port, self.kwargs = host, port, kwargs
        self.calls = []
        FakeSMTP.instances.append(self)

    def starttls(self, context=None):
        self.calls.append(('starttls', context))

    def login(self, username, password):
        self.calls.append(('login', username, password))

    def sendmail(self, from_email, recipients, body):
        self.calls.append(('sendmail', from_email, recipients))

    def quit(self):
        self.calls.append(('quit',))


class BackendTestCase(TenantTestCase):
    def setUp(self):
        super().setUp()
        override(self, **NO_ENV)
        FakeSMTP.instances = []
        getaddrinfo = mock.patch('apps.mail.guards.socket.getaddrinfo', return_value=infos(PUBLIC_ADDRESS))
        self.getaddrinfo = getaddrinfo.start()
        self.addCleanup(getaddrinfo.stop)
        public = mock.patch('apps.mail.guards._is_public',
                            side_effect=lambda ip: str(ip).startswith('198.51.100.'))
        public.start()
        self.addCleanup(public.stop)
        for name in ('PinnedSMTP', 'PinnedSMTP_SSL'):
            patcher = mock.patch.object(backends, name, side_effect=self.fake(name))
            setattr(self, name, patcher.start())
            self.addCleanup(patcher.stop)

    def fake(self, name):
        def make(host, port, *, address, **kwargs):
            smtp = FakeSMTP(host, port, address=address, kind=name, **kwargs)
            return smtp
        return make

    def send(self, msg=None, **kwargs):
        backend = backends.TenantMailBackend(**kwargs)
        return backend.send_messages([msg or message('shop@example.test')])


class StoreRoutingTests(BackendTestCase):
    def test_connects_to_the_vetted_address_with_starttls(self):
        store_row()
        self.assertEqual(self.send(), 1)
        smtp, = FakeSMTP.instances
        self.assertEqual((smtp.host, smtp.port, smtp.kwargs['address'], smtp.kwargs['kind']),
                         (HOST, 587, PUBLIC_ADDRESS, 'PinnedSMTP'))
        self.assertEqual(smtp.kwargs['timeout'], CONNECT_TIMEOUT)
        (name, context), login, sendmail, _quit = smtp.calls
        self.assertEqual(name, 'starttls')
        self.assertTrue(context.check_hostname)
        self.assertEqual(context.verify_mode, ssl.CERT_REQUIRED)
        self.assertEqual(login, ('login', 'acme-test-store', SECRET))
        self.assertEqual(sendmail[1], 'shop@example.test')

    def test_ssl(self):
        store_row(security='ssl', port=465)
        self.assertEqual(self.send(), 1)
        smtp, = FakeSMTP.instances
        self.assertEqual((smtp.kwargs['kind'], smtp.port), ('PinnedSMTP_SSL', 465))
        self.assertTrue(smtp.kwargs['context'].check_hostname)
        self.assertNotIn('starttls', [call[0] for call in smtp.calls])

    def test_checks_run_at_every_connection(self):
        store_row()
        self.send()
        self.getaddrinfo.return_value = infos('10.0.0.5')  # DNS changed after the save
        with self.assertRaises(MailHostRefused), self.assertLogs('primzel.audit', 'WARNING') as logs:
            self.send()
        self.assertEqual(len(FakeSMTP.instances), 1)
        line, = logs.output
        self.assertIn('action=refused', line)
        self.assertIn('scope=store', line)
        self.assertIn('result=private', line)
        self.assertNotIn(HOST, line)
        self.assertNotIn('10.0.0.5', line)

    def test_private_resolution_refused_before_any_socket(self):
        store_row()
        self.getaddrinfo.return_value = infos(PUBLIC_ADDRESS, '10.0.0.5')
        with self.assertRaises(MailHostRefused):
            self.send()
        self.assertEqual(FakeSMTP.instances, [])

    def test_fail_silently(self):
        store_row()
        self.getaddrinfo.return_value = infos('127.0.0.1')
        with self.assertLogs('primzel.audit', 'WARNING'):
            self.assertEqual(self.send(fail_silently=True), 0)
        self.assertEqual(FakeSMTP.instances, [])

    def test_store_without_tls_is_refused(self):
        store_row(security='none')
        with self.assertRaises(MailHostRefused) as caught, self.assertLogs('primzel.audit', 'WARNING'):
            self.send()
        self.assertEqual(caught.exception.reason, 'tls')

    def test_store_port_is_checked(self):
        store_row(port=6379)
        with self.assertRaises(MailHostRefused) as caught, self.assertLogs('primzel.audit', 'WARNING'):
            self.send()
        self.assertEqual(caught.exception.reason, 'port')

    def test_store_from_is_left_alone(self):
        platform_row(enabled=False)
        store_row()
        self.send(message('webmaster@localhost'))
        self.assertEqual(FakeSMTP.instances[0].calls[-2][1], 'webmaster@localhost')


class PlatformRoutingTests(BackendTestCase):
    def test_platform_may_use_a_private_address(self):
        platform_row()
        self.getaddrinfo.return_value = infos('10.0.0.5')
        self.assertEqual(self.send(), 1)
        smtp, = FakeSMTP.instances
        self.assertEqual((smtp.host, smtp.kwargs['address']), ('relay.example.test', '10.0.0.5'))

    def test_platform_needs_tls(self):
        platform_row(security='none')
        with self.assertRaises(MailHostRefused), self.assertLogs('primzel.audit', 'WARNING'):
            self.send()

    def test_platform_from_replaces_the_default_sender_only(self):
        platform_row()
        msg = message('webmaster@localhost')
        self.send(msg)
        self.assertEqual(FakeSMTP.instances[-1].calls[-2][1], 'platform@example.test')
        self.assertEqual(msg.from_email, 'webmaster@localhost')  # the caller's message is not changed
        self.send(message('shop@example.test'))
        self.assertEqual(FakeSMTP.instances[-1].calls[-2][1], 'shop@example.test')


class NotConfiguredTests(BackendTestCase):
    def test_raises(self):
        with self.assertRaises(MailNotConfigured), self.assertLogs('primzel.audit', 'WARNING') as logs:
            self.send()
        self.assertIn('result=not_configured', logs.output[0])

    def test_fail_silently(self):
        with self.assertLogs('primzel.audit', 'WARNING'):
            self.assertEqual(self.send(fail_silently=True), 0)

    def test_send_mail_api(self):
        with self.assertRaises(MailNotConfigured), self.assertLogs('primzel.audit', 'WARNING'):
            mail.send_mail('ACME-TEST', 'body', 'shop@example.test', ['customer@example.test'])


class EnvironmentTests(BackendTestCase):
    @override_settings(EMAIL_HOST='env.example.test', EMAIL_PORT=25, EMAIL_USE_TLS=False)
    def test_environment_uses_django_behaviour(self):
        with mock.patch('django.core.mail.backends.smtp.smtplib.SMTP') as smtp:
            self.assertEqual(self.send(), 1)
        smtp.assert_called_once()
        self.assertEqual(smtp.call_args.args, ('env.example.test', 25))
        self.getaddrinfo.assert_not_called()
        self.assertEqual(FakeSMTP.instances, [])


class PinnedClassTests(TenantTestCase):
    """The real pinned classes: the socket goes to the vetted address, TLS checks the configured host name."""

    def test_plain_socket_goes_to_the_address(self):
        smtp = backends.PinnedSMTP(address=PUBLIC_ADDRESS)
        smtp._host = HOST
        with mock.patch('smtplib.socket.create_connection') as create:
            smtp._get_socket(HOST, 587, 10)
        create.assert_called_once_with((PUBLIC_ADDRESS, 587), 10, None)

    def test_ssl_socket_checks_the_host_name(self):
        context = mock.Mock()
        smtp = backends.PinnedSMTP_SSL(address=PUBLIC_ADDRESS, context=context)
        smtp._host = HOST
        with mock.patch('smtplib.socket.create_connection') as create:
            smtp._get_socket(HOST, 465, 10)
        create.assert_called_once_with((PUBLIC_ADDRESS, 465), 10, None)
        context.wrap_socket.assert_called_once_with(create.return_value, server_hostname=HOST)

    def test_starttls_checks_the_host_name(self):
        smtp = backends.PinnedSMTP(address=PUBLIC_ADDRESS)
        smtp._host = HOST
        smtp.sock = mock.Mock()
        context = mock.Mock()
        with mock.patch.object(smtplib.SMTP, 'ehlo_or_helo_if_needed'), \
                mock.patch.object(smtplib.SMTP, 'has_extn', return_value=True), \
                mock.patch.object(smtplib.SMTP, 'docmd', return_value=(220, b'ready')), \
                mock.patch.object(smtplib.SMTP, 'ehlo'):
            smtp.starttls(context=context)
        context.wrap_socket.assert_called_once_with(mock.ANY, server_hostname=HOST)
