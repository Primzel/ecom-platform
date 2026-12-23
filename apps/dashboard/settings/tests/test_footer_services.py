from django.contrib.auth.models import AnonymousUser
from django.core.cache import cache
from django.core.exceptions import PermissionDenied
from django.db import connection

from apps.dashboard.ajax import InvalidData
from apps.dashboard.settings import footer_services
from apps.dashboard.settings.models import FooterSettings
from apps.dashboard.settings.tests.utils import TenantTestCase, make_user

BOX = {'icon': 'delivery', 'title': 'ACME-TEST Delivery', 'text': ''}
DEFAULTS = {'show_account_links': True, 'features': [], 'social_links': {}, 'show_contact': False,
            'show_payment_methods': True, 'copyright_text': ''}


class FooterServiceTests(TenantTestCase):
    def setUp(self):
        super().setUp()
        cache.clear()
        self.user = make_user('acme-test-staff', staff=True)

    def test_serialize_defaults_when_nothing_is_saved(self):
        self.assertEqual(footer_services.serialize_footer(None), dict(DEFAULTS, version=None))

    def test_first_save_creates_then_later_saves_update(self):
        row = footer_services.save_footer({'version': None, 'copyright_text': ' ACME-TEST © '}, self.user)
        self.assertEqual(FooterSettings.current().copyright_text, 'ACME-TEST ©')
        footer_services.save_footer({'version': row.version, 'features': [BOX], 'show_contact': True}, self.user)
        saved = FooterSettings.current()
        self.assertEqual((saved.features, saved.show_contact, saved.copyright_text), ([BOX], True, 'ACME-TEST ©'))

    def test_wrong_version_is_a_conflict(self):
        row = footer_services.save_footer({'version': None}, self.user)
        with self.assertRaises(footer_services.StaleFooterError):
            footer_services.save_footer({'version': None}, self.user)
        with self.assertRaises(footer_services.StaleFooterError):
            footer_services.save_footer({'version': 'stale', 'copyright_text': 'ACME-TEST'}, self.user)
        self.assertEqual(FooterSettings.current().version, row.version)

    def test_invalid_data_writes_nothing(self):
        with self.assertRaises(InvalidData) as ctx:
            footer_services.save_footer({'version': None, 'social_links': {'facebook': 'http://example.test/'},
                                         'show_contact': 'yes'}, self.user)
        self.assertEqual(set(ctx.exception.errors), {'social_links', 'show_contact'})
        self.assertFalse(FooterSettings.objects.exists())

    def test_non_staff_are_denied(self):
        inactive = make_user('acme-test-inactive', staff=True)
        inactive.is_active = False
        inactive.save()
        for user in [None, AnonymousUser(), make_user('acme-test-customer'), inactive]:
            with self.subTest(user=user):
                with self.assertRaises(PermissionDenied):
                    footer_services.save_footer({'version': None}, user)
        self.assertFalse(FooterSettings.objects.exists())

    def test_audit_has_field_names_only(self):
        with self.assertLogs('primzel.audit', 'INFO') as logs:
            footer_services.save_footer(
                {'version': None, 'social_links': {'x': 'https://example.test/acme-test-handle'}}, self.user)
        self.assertIn('settings_audit action=footer_created fields=social_links', logs.output[0])
        self.assertNotIn('acme-test-handle', logs.output[0])

    def test_unchanged_update_writes_nothing(self):
        row = footer_services.save_footer({'version': None, 'show_contact': True}, self.user)
        with self.assertNoLogs('primzel.audit', 'INFO'):
            same = footer_services.save_footer({'version': row.version, 'show_contact': True}, self.user)
        self.assertEqual(same.version, row.version)

    def test_cache_key_has_the_store_and_the_version(self):
        self.assertEqual(footer_services.cache_key(), 'store-footer:{}:none'.format(connection.schema_name))
        self.assertEqual(footer_services.cache_key('v1'), 'store-footer:{}:v1'.format(connection.schema_name))

    def test_a_save_shows_even_when_the_old_cache_entry_is_never_deleted(self):
        # Another worker's cache is never cleared by this worker's save; the version in the key covers that.
        row = footer_services.save_footer({'version': None, 'copyright_text': 'ACME-TEST old'}, self.user)
        self.assertEqual(footer_services.storefront_footer()['copyright_text'], 'ACME-TEST old')
        old_key = footer_services.cache_key(row.version)
        with self.captureOnCommitCallbacks(execute=False):
            footer_services.save_footer({'version': row.version, 'copyright_text': 'ACME-TEST new'}, self.user)
        self.assertIsNotNone(cache.get(old_key))
        self.assertEqual(footer_services.storefront_footer()['copyright_text'], 'ACME-TEST new')

    def test_storefront_footer_is_cached_and_refreshed_after_a_save(self):
        self.assertEqual(footer_services.storefront_footer(), dict(DEFAULTS, social=[]))
        with self.captureOnCommitCallbacks(execute=True):
            footer_services.save_footer(
                {'version': None, 'social_links': {'x': 'https://example.test/acme-test/x',
                                                   'facebook': 'https://example.test/acme-test/fb'}}, self.user)
        self.assertEqual(footer_services.storefront_footer()['social'], [
            {'key': 'facebook', 'label': 'Facebook', 'icon': 'facebook', 'url': 'https://example.test/acme-test/fb'},
            {'key': 'x', 'label': 'X', 'icon': 'twitter', 'url': 'https://example.test/acme-test/x'}])

    def test_broken_stored_json_drops_only_that_block(self):
        FooterSettings.objects.create(pk=1, copyright_text='ACME-TEST ©',
                                      features=[{'icon': 'not-allowed', 'title': 'ACME-TEST', 'text': ''}],
                                      social_links={'facebook': 'javascript:alert(1)'})
        with self.assertLogs('apps.dashboard.settings.footer_services', 'WARNING'):
            data = footer_services.storefront_footer()
        self.assertEqual((data['features'], data['social'], data['copyright_text']), ([], [], 'ACME-TEST ©'))
