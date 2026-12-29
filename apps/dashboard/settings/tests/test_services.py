import io
import time
from unittest import mock

from django.contrib.auth.models import AnonymousUser
from django.core import mail
from django.core.cache import cache
from django.core.exceptions import PermissionDenied
from django.core.files.uploadedfile import SimpleUploadedFile
from django.db import connection
from django.test import override_settings
from PIL import Image

from apps.dashboard.ajax import ActionError, InvalidData
from apps.dashboard.settings import services
from apps.dashboard.settings.models import Setting
from apps.dashboard.settings.tests.utils import TenantTestCase, image_file, make_setting, make_user


class ServiceTestCase(TenantTestCase):
    def setUp(self):
        super().setUp()
        cache.clear()
        self.user = make_user('acme-test-staff', staff=True)

    def current_version(self):
        return Setting.current().version


class AccessTests(ServiceTestCase):
    def denied_users(self):
        inactive = make_user('acme-test-inactive', staff=True)
        inactive.is_active = False
        inactive.save()
        return [None, AnonymousUser(), make_user('acme-test-customer'), inactive]

    def test_writes_and_sends_are_denied_to_non_staff(self):
        setting = make_setting()
        for user in self.denied_users():
            with self.subTest(user=user):
                with self.assertRaises(PermissionDenied):
                    services.save_settings({'version': setting.version, 'tagline': 'ACME-TEST'}, user)
                with self.assertRaises(PermissionDenied):
                    services.set_logo(setting.version, image_file(), user)
                with self.assertRaises(PermissionDenied):
                    services.send_test_email(user)


class SerializeTests(ServiceTestCase):
    @override_settings(OSCAR_DEFAULT_CURRENCY='GBP')
    def test_defaults_when_nothing_is_saved(self):
        self.assertEqual(services.serialize(None), {
            'version': None, 'store_name': '', 'tagline': '', 'logo_url': None, 'logo_size': '100x100',
            'store_from_email': '', 'store_phone_number': '', 'currency': 'GBP'})

    def test_saved_values(self):
        setting = make_setting(tagline='ACME-TEST Tagline', logo=True, store_from_email='shop@example.test')
        data = services.serialize(setting)
        self.assertEqual(data['version'], setting.version)
        self.assertEqual(data['store_name'], 'ACME-TEST Store')
        self.assertEqual(data['tagline'], 'ACME-TEST Tagline')
        self.assertTrue(data['logo_url'])
        self.assertEqual(data['store_from_email'], 'shop@example.test')
        self.assertEqual(data['store_phone_number'], '')


class SaveSettingsTests(ServiceTestCase):
    def test_first_save_creates_the_active_row(self):
        with self.assertLogs('primzel.audit', 'INFO') as logs:
            setting = services.save_settings({'version': None, 'store_name': 'ACME-TEST Store'}, self.user)
        self.assertTrue(setting.is_active)
        self.assertEqual(Setting.current(), setting)
        self.assertEqual(setting.logo_size, '100x100')
        self.assertIn('settings_audit action=created fields=store_name user_id={} schema={}'.format(
            self.user.pk, connection.schema_name), logs.output[0])

    def test_first_save_needs_a_store_name(self):
        with self.assertRaises(InvalidData) as raised:
            services.save_settings({'version': None, 'tagline': 'ACME-TEST'}, self.user)
        self.assertIn('store_name', raised.exception.errors)
        self.assertFalse(Setting.objects.exists())

    def test_creating_when_settings_exist_is_a_conflict(self):
        make_setting()
        with self.assertRaises(services.StaleSettingsError):
            services.save_settings({'version': None, 'store_name': 'ACME-TEST Second'}, self.user)
        self.assertEqual(Setting.objects.count(), 1)

    def test_update_changes_only_the_given_fields_and_bumps_the_version(self):
        setting = make_setting(tagline='ACME-TEST Tagline')
        before = setting.version
        time.sleep(0.001)
        updated = services.save_settings({'version': before, 'store_phone_number': '+1 (555) 010-0000'}, self.user)
        self.assertEqual(updated.store_phone_number, '+1 (555) 010-0000')
        self.assertEqual(updated.tagline, 'ACME-TEST Tagline')
        self.assertNotEqual(updated.version, before)

    def test_stale_or_missing_version_is_a_conflict(self):
        setting = make_setting()
        for version in ('2000-01-01T00:00:00', None, 123):
            with self.subTest(version=version):
                with self.assertRaises(services.StaleSettingsError):
                    services.save_settings({'version': version, 'tagline': 'ACME-TEST'}, self.user)
        setting.refresh_from_db()
        self.assertIsNone(setting.tagline)

    def test_unchanged_save_writes_nothing(self):
        setting = make_setting()
        with self.assertNoLogs('primzel.audit', 'INFO'):
            result = services.save_settings({'version': setting.version, 'store_name': 'ACME-TEST Store'},
                                            self.user)
        self.assertEqual(result.version, setting.version)

    def test_invalid_values_are_rejected_with_field_errors(self):
        setting = make_setting()
        cases = {
            'logo_size': '601x10',
            'store_from_email': 'not-an-address',
            'store_phone_number': '<script>',
            'store_name': 'ACME-TEST\nSubject: injected',
            'tagline': 'ACME-TEST\rline',
        }
        for field, value in cases.items():
            with self.subTest(field=field):
                with self.assertRaises(InvalidData) as raised:
                    services.save_settings({'version': setting.version, field: value}, self.user)
                self.assertIn(field, raised.exception.errors)

    def test_non_text_values_are_rejected(self):
        setting = make_setting()
        with self.assertRaises(InvalidData) as raised:
            services.save_settings({'version': setting.version, 'tagline': {'x': 1}}, self.user)
        self.assertIn('tagline', raised.exception.errors)

    def test_null_means_empty(self):
        setting = make_setting(tagline='ACME-TEST Tagline')
        updated = services.save_settings({'version': setting.version, 'tagline': None}, self.user)
        self.assertFalse(updated.tagline)

    def test_audit_lists_field_names_but_no_values(self):
        setting = make_setting()
        with self.assertLogs('primzel.audit', 'INFO') as logs:
            services.save_settings({'version': setting.version, 'store_from_email': 'secret@example.test',
                                    'store_phone_number': '555 010 9999'}, self.user)
        line = logs.output[0]
        self.assertIn('action=updated fields=store_from_email,store_phone_number', line)
        self.assertNotIn('secret', line)
        self.assertNotIn('9999', line)


class LogoTests(ServiceTestCase):
    def test_upload_and_remove(self):
        setting = make_setting()
        with self.assertLogs('primzel.audit', 'INFO') as logs:
            updated = services.set_logo(setting.version, image_file('ACME-TEST Secret.png'), self.user)
        self.assertTrue(updated.logo.name.startswith('logo/{}/'.format(connection.schema_name)))
        self.assertNotIn('Secret', updated.logo.name)
        self.assertIn('action=logo_uploaded fields=logo', logs.output[0])
        self.assertNotIn('Secret', logs.output[0])
        removed = services.set_logo(updated.version, None, self.user)
        self.assertFalse(removed.logo)
        self.assertFalse(Setting.current().logo)

    def test_needs_saved_settings_first(self):
        with self.assertRaises(ActionError):
            services.set_logo(None, image_file(), self.user)

    def test_stale_version_is_a_conflict(self):
        make_setting()
        with self.assertRaises(services.StaleSettingsError):
            services.set_logo('2000-01-01T00:00:00', image_file(), self.user)

    def test_rejects_oversize_non_images_svg_and_gif(self):
        setting = make_setting()
        files = [
            SimpleUploadedFile('acme-test.png', b'0' * (services.MAX_LOGO_BYTES + 1), content_type='image/png'),
            SimpleUploadedFile('acme-test.png', b'not an image', content_type='image/png'),
            SimpleUploadedFile('acme-test.svg', b'<svg xmlns="http://www.w3.org/2000/svg"/>',
                               content_type='image/svg+xml'),
            image_file('acme-test.gif', fmt='GIF'),
        ]
        for upload in files:
            with self.subTest(name=upload.name):
                with self.assertRaises(InvalidData) as raised:
                    services.set_logo(setting.version, upload, self.user)
                self.assertIn('logo', raised.exception.errors)
        self.assertFalse(Setting.current().logo)

    def flat_png(self, width, height):
        buffer = io.BytesIO()
        Image.new('RGB', (width, height), (10, 20, 30)).save(buffer, 'PNG')
        return SimpleUploadedFile('acme-test.png', buffer.getvalue(), content_type='image/png')

    def test_rejects_logos_wider_or_taller_than_the_cap(self):
        setting = make_setting()
        for size in [(services.MAX_LOGO_SIDE + 1, 10), (10, services.MAX_LOGO_SIDE + 1)]:
            with self.subTest(size=size):
                with self.assertLogs('primzel.audit', 'INFO') as logs:
                    services.audit_logger.info('sentinel')  # assertLogs fails on no output; this is the baseline
                    with self.assertRaises(InvalidData) as raised:
                        services.set_logo(setting.version, self.flat_png(*size), self.user)
                self.assertEqual(len(logs.output), 1)
                self.assertIn('logo', raised.exception.errors)
        self.assertFalse(Setting.current().logo)

    def test_accepts_a_logo_at_the_cap(self):
        setting = make_setting()
        updated = services.set_logo(setting.version, self.flat_png(services.MAX_LOGO_SIDE, 10), self.user)
        self.assertTrue(updated.logo)


class TestEmailTests(ServiceTestCase):
    def setUp(self):
        super().setUp()
        # Enabled here because a class-level @override_settings is not applied by the tenant test base class.
        platform_sender = override_settings(OSCAR_FROM_EMAIL='platform@example.test')
        platform_sender.enable()
        self.addCleanup(platform_sender.disable)

    def test_sends_to_the_users_own_address_from_the_saved_sender(self):
        make_setting(store_from_email='shop@example.test')
        with self.assertLogs('primzel.audit', 'INFO') as logs:
            sent_to = services.send_test_email(self.user)
        self.assertEqual(sent_to, self.user.email)
        self.assertEqual(len(mail.outbox), 1)
        self.assertEqual(mail.outbox[0].to, [self.user.email])
        self.assertEqual(mail.outbox[0].from_email, 'shop@example.test')
        self.assertIn('action=test_email_sent fields=-', logs.output[0])
        self.assertNotIn('example.test', logs.output[0])

    def test_falls_back_to_the_platform_sender(self):
        make_setting()
        services.send_test_email(self.user)
        self.assertEqual(mail.outbox[0].from_email, 'platform@example.test')

    def test_one_per_minute_per_user(self):
        make_setting()
        services.send_test_email(self.user)
        with self.assertRaises(services.RateLimited):
            services.send_test_email(self.user)
        services.send_test_email(make_user('acme-test-other-staff', staff=True))
        self.assertEqual(len(mail.outbox), 2)

    def test_needs_an_address_and_saved_settings(self):
        with self.assertRaises(ActionError):
            services.send_test_email(self.user)
        make_setting()
        self.user.email = ''
        self.user.save()
        with self.assertRaises(ActionError):
            services.send_test_email(self.user)
        self.assertEqual(len(mail.outbox), 0)

    def test_send_failure_is_reported_without_details(self):
        make_setting()
        with mock.patch('apps.dashboard.settings.services.EmailMessage.send',
                        side_effect=OSError('smtp said no to secret@example.test')):
            with self.assertLogs('apps.dashboard.settings.services', 'WARNING') as logs:
                with self.assertRaises(ActionError):
                    services.send_test_email(self.user)
        self.assertNotIn('secret', logs.output[0])


class StoreFromEmailTests(ServiceTestCase):
    def test_saved_address_or_default(self):
        self.assertEqual(services.get_store_from_email('platform@example.test'), 'platform@example.test')
        setting = make_setting()
        self.assertIsNone(services.get_store_from_email())
        setting.store_from_email = 'shop@example.test'
        setting.save()
        self.assertEqual(services.get_store_from_email('platform@example.test'), 'shop@example.test')
