import time

from django.apps import apps as django_apps
from django.core.exceptions import ValidationError
from django.db import IntegrityError, connection, transaction
from django.test import SimpleTestCase

from apps.dashboard.settings.apps import SettingsConfig
from apps.dashboard.settings.models import Setting, logo_upload_to, parse_logo_size, validate_logo_size, validate_phone
from apps.dashboard.settings.tests.utils import TenantTestCase, make_setting


class AppConfigTests(SimpleTestCase):
    def test_settings_config_is_loaded_with_the_old_label(self):
        config = django_apps.get_app_config('settings')
        self.assertIsInstance(config, SettingsConfig)
        self.assertEqual(config.name, 'apps.dashboard.settings')
        self.assertEqual(config.label, 'settings')
        self.assertEqual(config.default_permissions, ['is_staff'])
        self.assertEqual(Setting._meta.db_table, 'settings_setting')


class ValidatorTests(SimpleTestCase):
    def test_logo_size_accepts_plain_sizes_within_bounds(self):
        for value in ('16x16', '100x100', '600x600', '60x150'):
            with self.subTest(value=value):
                validate_logo_size(value)
        self.assertEqual(parse_logo_size('60x150'), (60, 150))

    def test_logo_size_rejects_everything_else(self):
        for value in ('', '0x0', '15x100', '100x601', '601x10', 'abc', '100', 'x100', '100x100;x', '100x100\n',
                      ' 100x100', '１００x100', 'height x width'):
            with self.subTest(value=value):
                self.assertIsNone(parse_logo_size(value))
                with self.assertRaises(ValidationError):
                    validate_logo_size(value)

    def test_phone_accepts_digits_and_phone_punctuation(self):
        for value in ('', '+1 (555) 010-0000', '555.010.0000'):
            with self.subTest(value=value):
                validate_phone(value)

    def test_phone_rejects_letters_markup_and_line_breaks(self):
        for value in ('ACME', '<script>', '555\n', '555;1'):
            with self.subTest(value=value):
                with self.assertRaises(ValidationError):
                    validate_phone(value)


class LogoPathTests(TenantTestCase):
    def test_logo_path_is_random_and_per_store(self):
        path = logo_upload_to(None, 'ACME-TEST Secret Name.PNG')
        self.assertTrue(path.startswith('logo/{}/'.format(connection.schema_name)))
        self.assertTrue(path.endswith('.png'))
        self.assertNotIn('Secret', path)
        self.assertNotEqual(path, logo_upload_to(None, 'ACME-TEST Secret Name.PNG'))

    def test_unknown_extensions_are_dropped(self):
        self.assertNotIn('.', logo_upload_to(None, 'acme-test.exe').rsplit('/', 1)[1])


class SettingModelTests(TenantTestCase):
    def test_current_returns_the_active_row_or_none(self):
        self.assertIsNone(Setting.current())
        make_setting(store_name='ACME-TEST Old', is_active=False)
        active = make_setting()
        self.assertEqual(Setting.current(), active)
        self.assertEqual(Setting.effective_settings.get(), active)

    def test_only_one_row_can_be_active(self):
        make_setting()
        with self.assertRaises(IntegrityError), transaction.atomic():
            make_setting(store_name='ACME-TEST Second')
        make_setting(store_name='ACME-TEST Inactive', is_active=False)
        self.assertEqual(Setting.objects.count(), 2)

    def test_version_changes_on_save(self):
        setting = make_setting()
        before = setting.version
        time.sleep(0.001)
        setting.save()
        self.assertNotEqual(setting.version, before)

    def test_logo_is_optional(self):
        setting = make_setting()
        setting.full_clean()
        self.assertFalse(setting.logo)
