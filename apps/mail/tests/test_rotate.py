from io import StringIO
from unittest import mock

from cryptography.fernet import Fernet
from django.core.management import CommandError, call_command
from django.db import connection
from django.test import override_settings
from django_tenants.utils import schema_context

from apps.dashboard.settings.models import StoreMailSettings
from apps.mail import crypto
from apps.mail.models import PlatformMailSettings
from apps.mail.tests.helpers import SECRET, TenantTestCase, platform_row, store_row

KEY_A = Fernet.generate_key().decode('ascii')
KEY_B = Fernet.generate_key().decode('ascii')


def raw(table):
    with connection.cursor() as cursor:
        cursor.execute('SELECT password FROM {} WHERE id = %s'.format(table), [1])
        return cursor.fetchone()[0]


class RotateTests(TenantTestCase):
    def setUp(self):
        super().setUp()
        with override_settings(MAIL_SECRET_KEYS=[KEY_A]):
            platform_row()
            store_row()
        self.old = {'platform': self.platform_raw(), 'store': raw('settings_storemailsettings')}

    def platform_raw(self):
        with schema_context('public'):
            return raw('mail_platformmailsettings')

    def run_command(self, *args):
        out, err = StringIO(), StringIO()
        call_command('rotate_mail_secrets', *args, stdout=out, stderr=err)
        return out.getvalue() + err.getvalue()

    def test_rotation_re_encrypts_platform_and_store_rows(self):
        with override_settings(MAIL_SECRET_KEYS=[KEY_B, KEY_A]):
            output = self.run_command()
        self.assertNotIn(SECRET, output)
        self.assertIn('schema=public rows=1', output)
        self.assertIn('schema={} rows=1'.format(self.tenant.schema_name), output)
        self.assertNotEqual(self.platform_raw(), self.old['platform'])
        with override_settings(MAIL_SECRET_KEYS=[KEY_B]):
            self.assertEqual(crypto.decrypt(self.platform_raw()), SECRET)
            self.assertEqual(crypto.decrypt(raw('settings_storemailsettings')), SECRET)
            self.assertEqual(StoreMailSettings.current().password, SECRET)
            self.assertEqual(PlatformMailSettings.current().password, SECRET)

    def test_dry_run_writes_nothing(self):
        with override_settings(MAIL_SECRET_KEYS=[KEY_B, KEY_A]):
            output = self.run_command('--dry-run')
        self.assertIn('(dry run)', output)
        self.assertIn('rows=1', output)
        self.assertEqual(self.platform_raw(), self.old['platform'])
        self.assertEqual(raw('settings_storemailsettings'), self.old['store'])

    def test_wrong_keys_fail_without_values(self):
        with override_settings(MAIL_SECRET_KEYS=[KEY_B]):
            out, err = StringIO(), StringIO()
            with self.assertRaises(CommandError), self.assertLogs('primzel.audit', 'WARNING') as logs:
                call_command('rotate_mail_secrets', stdout=out, stderr=err)
        output = out.getvalue() + err.getvalue() + '\n'.join(logs.output)
        self.assertIn('error=MailSecretDecryptionError', output)
        for value in (SECRET, self.old['platform'], self.old['store'], KEY_A, KEY_B):
            self.assertNotIn(value, output)
        self.assertEqual(self.platform_raw(), self.old['platform'])

    def test_one_failing_schema_makes_the_command_fail(self):
        real = __import__('apps.mail.management.commands.rotate_mail_secrets', fromlist=['x'])
        original = real.rotate_rows

        def flaky(model, dry_run):
            if model is StoreMailSettings:
                raise RuntimeError('ACME-TEST ' + SECRET)
            return original(model, dry_run)

        with override_settings(MAIL_SECRET_KEYS=[KEY_B, KEY_A]), \
                mock.patch.object(real, 'rotate_rows', side_effect=flaky):
            out, err = StringIO(), StringIO()
            with self.assertRaises(CommandError):
                call_command('rotate_mail_secrets', stdout=out, stderr=err)
        output = out.getvalue() + err.getvalue()
        self.assertIn('error=RuntimeError', output)
        self.assertNotIn(SECRET, output)
