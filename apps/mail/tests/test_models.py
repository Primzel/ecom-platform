from django.contrib.auth.models import Permission
from django.db import IntegrityError, connection, transaction
from django_tenants.utils import schema_context

from apps.dashboard.settings.models import StoreMailSettings
from apps.mail.models import PlatformMailSettings
from apps.mail.tests.helpers import (SECRET, TenantTestCase, create_other_tenant, drop_other_tenant, platform_row,
                                     store_row)


class StoreMailSettingsTests(TenantTestCase):
    def test_only_one_row(self):
        store_row()
        with self.assertRaises(IntegrityError), transaction.atomic():
            StoreMailSettings.objects.create(pk=2, host='smtp.example.test')

    def test_password_is_stored_encrypted(self):
        store_row()
        with connection.cursor() as cursor:
            cursor.execute('SELECT password FROM settings_storemailsettings WHERE id = %s', [1])
            raw = cursor.fetchone()[0]
        self.assertTrue(raw.startswith('enc:v1:'))
        self.assertNotIn(SECRET, raw)
        self.assertEqual(StoreMailSettings.current().password, SECRET)

    def test_password_set(self):
        self.assertFalse(store_row(password='').password_set)
        self.assertTrue(store_row(password=SECRET).password_set)

    def test_current_is_none_without_a_row(self):
        self.assertIsNone(StoreMailSettings.current())

    def test_defaults(self):
        row = StoreMailSettings.objects.create(pk=1)
        self.assertEqual((row.enabled, row.port, row.security, row.version), (False, 587, 'starttls', 1))

    def test_permission_exists(self):
        self.assertTrue(Permission.objects.filter(codename='change_mail_server',
                                                  content_type__app_label='settings').exists())

    def test_platform_table_is_not_in_the_store_schema(self):
        with connection.cursor() as cursor:
            cursor.execute('SELECT to_regclass(%s)', [connection.schema_name + '.mail_platformmailsettings'])
            self.assertIsNone(cursor.fetchone()[0])


class PlatformMailSettingsTests(TenantTestCase):
    def test_only_one_row(self):
        platform_row()
        with schema_context('public'):
            with self.assertRaises(IntegrityError), transaction.atomic():
                PlatformMailSettings.objects.create(pk=2, host='relay.example.test')

    def test_current_from_a_store_schema(self):
        self.assertIsNone(PlatformMailSettings.current())
        platform_row()
        self.assertEqual(connection.schema_name, self.tenant.schema_name)
        current = PlatformMailSettings.current()
        self.assertEqual(current.host, 'relay.example.test')
        self.assertEqual(current.password, SECRET)
        self.assertEqual(connection.schema_name, self.tenant.schema_name)

    def test_password_is_stored_encrypted(self):
        platform_row()
        with schema_context('public'), connection.cursor() as cursor:
            cursor.execute('SELECT password FROM mail_platformmailsettings WHERE id = %s', [1])
            self.assertTrue(cursor.fetchone()[0].startswith('enc:v1:'))


class StoreIsolationTests(TenantTestCase):
    @classmethod
    def setUpClass(cls):
        super().setUpClass()
        cls.addClassCleanup(drop_other_tenant)
        cls.other = create_other_tenant()

    def test_rows_are_per_store(self):
        store_row(host='a.example.test')
        with schema_context(self.other.schema_name):
            self.assertIsNone(StoreMailSettings.current())
            store_row(host='b.example.test')
        self.assertEqual(StoreMailSettings.current().host, 'a.example.test')
        with schema_context(self.other.schema_name):
            self.assertEqual(StoreMailSettings.current().host, 'b.example.test')
