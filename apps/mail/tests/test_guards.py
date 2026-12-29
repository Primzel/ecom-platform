"""Outbound SMTP checks. getaddrinfo is patched: no real DNS. Public addresses use documentation ranges, which are
not globally routable, so tests that need them to pass patch _is_public."""
import ipaddress
import socket
from unittest import mock

from django.test import SimpleTestCase

from apps.mail import guards

HOST = 'smtp.example.test'
PRIVATE = ['127.0.0.1', '::1', '10.0.0.5', '172.16.0.1', '192.168.1.10', '169.254.169.254', '100.64.0.1',
           '0.0.0.0', '224.0.0.1', '::ffff:127.0.0.1', 'fe80::1', 'fc00::1', '::', '255.255.255.255']


def infos(*addresses):
    result = []
    for address in addresses:
        family = socket.AF_INET6 if ':' in address else socket.AF_INET
        sockaddr = (address, 587, 0, 0) if family == socket.AF_INET6 else (address, 587)
        result.append((family, socket.SOCK_STREAM, 6, '', sockaddr))
    return result


class StaticCheckTests(SimpleTestCase):
    def assertRefused(self, reason, host=HOST, port=587, security='starttls'):
        with self.assertRaises(guards.MailHostRefused) as caught:
            guards.check_static(host, port, security)
        self.assertEqual(caught.exception.reason, reason)
        if host:
            self.assertNotIn(host, str(caught.exception))

    def test_ports(self):
        for port in (24, 80, 6379, 5432, 0, 65536):
            with self.subTest(port=port):
                self.assertRefused('port', port=port)
        for port in (25, 465, 587, 2525):
            with self.subTest(port=port):
                guards.check_static(HOST, port, 'starttls')

    def test_tls_is_required(self):
        for security in ('', 'none', None, 'STARTTLS'):
            with self.subTest(security=security):
                self.assertRefused('tls', security=security)
        guards.check_static(HOST, 465, 'ssl')

    def test_host_syntax(self):
        for host in ('', '-bad.example.test', 'a' * 254, 'smtp.example.test:25', 'http://x', 'a..b',
                     'smtp example.test', 'smtp.example.test\n', 'b\u00e4d.example.test', None):
            with self.subTest(host=host):
                self.assertRefused('syntax', host=host)
        for host in ('smtp.example.test', 'smtp.example.test.', '198.51.100.7', '2001:db8::25'):
            with self.subTest(host=host):
                guards.check_static(host, 587, 'starttls')


@mock.patch('apps.mail.guards.socket.getaddrinfo')
class ResolveTests(SimpleTestCase):
    def test_private_addresses_refused(self, getaddrinfo):
        for address in PRIVATE:
            with self.subTest(address=address):
                getaddrinfo.return_value = infos(address)
                with self.assertRaises(guards.MailHostRefused) as caught:
                    guards.resolve_addresses(HOST, 587, public_only=True)
                self.assertEqual(caught.exception.reason, 'private')
                self.assertNotIn(HOST, str(caught.exception))
                self.assertNotIn(address, str(caught.exception))

    def test_real_is_public_rejects_private_addresses(self, getaddrinfo):
        for address in PRIVATE:
            with self.subTest(address=address):
                self.assertFalse(guards._is_public(ipaddress.ip_address(address)))

    def test_every_address_must_be_public(self, getaddrinfo):
        getaddrinfo.return_value = infos('198.51.100.7', '10.0.0.5')
        with mock.patch('apps.mail.guards._is_public', side_effect=lambda ip: str(ip) == '198.51.100.7'):
            with self.assertRaises(guards.MailHostRefused) as caught:
                guards.resolve_addresses(HOST, 587, public_only=True)
        self.assertEqual(caught.exception.reason, 'private')

    def test_public_addresses_returned_in_order(self, getaddrinfo):
        getaddrinfo.return_value = infos('198.51.100.7', '2001:db8::25', '198.51.100.7')
        with mock.patch('apps.mail.guards._is_public', return_value=True):
            self.assertEqual(guards.resolve_addresses(HOST, 587, public_only=True), ['198.51.100.7', '2001:db8::25'])
        getaddrinfo.assert_called_once_with(HOST, 587, type=socket.SOCK_STREAM)

    def test_unresolvable(self, getaddrinfo):
        for error in (socket.gaierror(-2, 'Name or service not known'), UnicodeError('label too long')):
            with self.subTest(error=type(error).__name__):
                getaddrinfo.side_effect = error
                with self.assertRaises(guards.MailHostRefused) as caught:
                    guards.resolve_addresses(HOST, 587, public_only=True)
                self.assertEqual(caught.exception.reason, 'unresolvable')
                self.assertIsNone(caught.exception.__cause__)

    def test_no_addresses_is_unresolvable(self, getaddrinfo):
        getaddrinfo.return_value = []
        with self.assertRaises(guards.MailHostRefused) as caught:
            guards.resolve_addresses(HOST, 587, public_only=True)
        self.assertEqual(caught.exception.reason, 'unresolvable')

    def test_private_allowed_when_not_public_only(self, getaddrinfo):
        getaddrinfo.return_value = infos('10.0.0.5')
        self.assertEqual(guards.resolve_addresses(HOST, 587, public_only=False), ['10.0.0.5'])
