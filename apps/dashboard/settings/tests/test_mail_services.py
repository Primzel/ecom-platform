"""Store mail server service. getaddrinfo and _is_public are patched: no real DNS."""
from unittest import mock

from django.contrib.auth.models import AnonymousUser, Permission
from django.core.exceptions import PermissionDenied
from django_tenants.utils import schema_context

from apps.dashboard.ajax import InvalidData
from apps.dashboard.settings import mail_services
from apps.dashboard.settings.models import StoreMailSettings
from apps.dashboard.settings.services import StaleSettingsError
from apps.mail.models import PlatformMailSettings
from apps.mail.tests.helpers import HOST, PUBLIC_ADDRESS, SECRET, TenantTestCase, infos, make_user, store_row

VALID = {'version': None, 'enabled': True, 'host': HOST, 'port': 587, 'security': 'starttls',
         'username': 'acme-test-store', 'password': SECRET}


def grant(user):
    user.user_permissions.add(Permission.objects.get(codename='change_mail_server',
                                                     content_type__app_label='settings'))
    return type(user).objects.get(pk=user.pk)  # fresh object: the permission cache is per instance


class MailServiceTestCase(TenantTestCase):
    def setUp(self):
        super().setUp()
        getaddrinfo = mock.patch('apps.mail.guards.socket.getaddrinfo', return_value=infos(PUBLIC_ADDRESS))
        self.getaddrinfo = getaddrinfo.start()
        self.addCleanup(getaddrinfo.stop)
        public = mock.patch('apps.mail.guards._is_public', side_effect=lambda ip: str(ip).startswith('198.51.100.'))
        public.start()
        self.addCleanup(public.stop)
        self.manager = grant(make_user('acme-test-mail-manager', staff=True))

    def save(self, user=None, **changes):
        return mail_services.save_mail_settings({**VALID, **changes}, user or self.manager)

    def errors(self, **changes):
        with self.assertRaises(InvalidData) as caught:
            self.save(**changes)
        return caught.exception.errors


class AccessTests(MailServiceTestCase):
    def test_denied(self):
        inactive_super = make_user('acme-test-inactive-super', staff=True)
        inactive_super.is_superuser, inactive_super.is_active = True, False
        inactive_super.save()
        inactive_manager = grant(make_user('acme-test-inactive-manager', staff=True))
        inactive_manager.is_active = False
        inactive_manager.save()
        customer_with_perm = grant(make_user('acme-test-customer-perm'))
        for user in (None, AnonymousUser(), make_user('acme-test-customer'), make_user('acme-test-staff', staff=True),
                     inactive_super, inactive_manager, customer_with_perm):
            with self.subTest(user=getattr(user, 'username', user)):
                self.assertFalse(mail_services.can_manage_mail(user))
                with self.assertRaises(PermissionDenied):
                    mail_services.save_mail_settings(dict(VALID), user)
                with self.assertRaises(PermissionDenied):
                    mail_services.load_mail_settings(user)
        self.assertFalse(StoreMailSettings.objects.exists())

    def test_allowed(self):
        superuser = make_user('acme-test-super', staff=True)
        superuser.is_superuser = True
        superuser.save()
        for user in (self.manager, superuser):
            with self.subTest(user=user.username):
                self.assertTrue(mail_services.can_manage_mail(user))
                mail_services.load_mail_settings(user)


class SerializeTests(MailServiceTestCase):
    def test_defaults(self):
        self.assertEqual(mail_services.serialize_mail(None), {
            'version': None, 'enabled': False, 'host': '', 'port': 587, 'security': 'starttls', 'username': '',
            'password_set': False})

    def test_never_includes_the_password(self):
        data = mail_services.serialize_mail(store_row())
        self.assertNotIn('password', data)
        self.assertTrue(data['password_set'])
        self.assertNotIn(SECRET, repr(data))


class SaveTests(MailServiceTestCase):
    def test_create_and_update(self):
        row = self.save()
        self.assertEqual((row.pk, row.enabled, row.host, row.password, row.version), (1, True, HOST, SECRET, 1))
        row = self.save(version=1, username='acme-test-other', password='')
        self.assertEqual((row.username, row.password, row.version), ('acme-test-other', SECRET, 2))

    def test_blank_or_missing_password_keeps_it(self):
        self.save()
        data = {**VALID, 'version': 1}
        del data['password']
        self.assertEqual(mail_services.save_mail_settings(data, self.manager).password, SECRET)
        self.assertEqual(self.save(version=1, password=None, port=465, security='ssl').password, SECRET)

    def test_clear_password(self):
        self.save()
        with self.assertLogs('primzel.audit', 'INFO') as logs:
            row = self.save(version=1, password='', clear_password=True)
        self.assertEqual(row.password, '')
        self.assertIn('action=password_cleared', '\n'.join(logs.output))

    def test_unchanged_save_keeps_the_version(self):
        self.save()
        self.assertEqual(self.save(version=1, password='').version, 1)

    def test_stale_version(self):
        self.save()
        for version in (None, 2, '1', 0):
            with self.subTest(version=version), self.assertRaises(StaleSettingsError):
                self.save(version=version, username='acme-test-x')

    def test_first_save_with_a_version_is_stale(self):
        with self.assertRaises(StaleSettingsError):
            self.save(version=1)

    def test_enabled_checks(self):
        cases = [({'port': 6379}, 'port'), ({'port': 80}, 'port'), ({'security': 'none'}, 'security'),
                 ({'host': ''}, 'host'), ({'host': '-bad.example.test'}, 'host'), ({'host': 'smtp.example.test:25'},
                                                                                    'host')]
        for changes, field in cases:
            with self.subTest(changes=changes):
                errors = self.errors(**changes)
                self.assertIn(field, errors)
                self.assertNotIn(HOST, repr(errors))

    def test_private_or_unresolvable_host(self):
        for addresses in (infos('127.0.0.1'), infos(PUBLIC_ADDRESS, '10.0.0.5'), infos('169.254.169.254')):
            with self.subTest(addresses=addresses):
                self.getaddrinfo.return_value = addresses
                errors = self.errors()
                self.assertIn('host', errors)
                self.assertNotIn(HOST, repr(errors))
        self.getaddrinfo.side_effect = OSError('ACME-TEST resolver failure')
        self.assertIn('host', self.errors())
        self.assertFalse(StoreMailSettings.objects.exists())

    def test_type_checks(self):
        for changes, field in (({'port': 'abc'}, 'port'), ({'port': True}, 'port'), ({'enabled': 'yes'}, 'enabled'),
                               ({'host': 5}, 'host'), ({'username': 'u' * 255}, 'username'),
                               ({'password': 7}, 'password'), ({'security': 'tls1'}, 'security'),
                               ({'clear_password': 'yes'}, 'clear_password')):
            with self.subTest(changes=changes):
                self.assertIn(field, self.errors(**changes))

    def test_disabling_needs_no_host_checks(self):
        self.getaddrinfo.return_value = infos('10.0.0.5')
        row = self.save(enabled=False, host='', port=6379)
        self.assertFalse(row.enabled)
        self.getaddrinfo.assert_not_called()

    def test_audit_names_fields_only(self):
        with self.assertLogs('primzel.audit', 'INFO') as logs:
            self.save()
        line = '\n'.join(logs.output)
        self.assertIn('mail_audit action=saved scope=store', line)
        self.assertIn('fields=enabled,host,password,username', line)
        self.assertIn('user_id={}'.format(self.manager.pk), line)
        for value in (SECRET, HOST, 'acme-test-store', PUBLIC_ADDRESS):
            self.assertNotIn(value, line)

    def test_never_writes_platform_settings(self):
        self.save()
        with schema_context('public'):
            self.assertFalse(PlatformMailSettings.objects.exists())


class MissingKeyTests(MailServiceTestCase):
    def test_missing_keys_are_a_plain_error(self):
        from django.test import override_settings
        from apps.dashboard.ajax import ActionError
        self.save()
        with override_settings(MAIL_SECRET_KEYS=[]):
            with self.assertRaises(ActionError) as caught:
                mail_services.load_mail_settings(self.manager)
            self.assertNotIn(SECRET, str(caught.exception))
            with self.assertRaises(ActionError):
                self.save(version=1, password='ACME-TEST-new')
