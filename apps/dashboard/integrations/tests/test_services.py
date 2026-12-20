import hashlib
from types import SimpleNamespace

from django.contrib.auth.models import AnonymousUser
from django.core.cache import cache
from django.core.exceptions import PermissionDenied
from django.db import connection

from apps.dashboard.ajax import ActionError, InvalidData
from apps.dashboard.integrations import services, zones
from apps.dashboard.integrations.models import ConsentSettings, CustomScript, Integration, IntegrationEvent
from apps.dashboard.integrations.tests.utils import (TenantTestCase, make_user, manager, script_data, scripter,
                                                     set_feature)
from apps.subscriptions.guards import FeatureDisabled

GA4 = {'enabled': True, 'config': {'measurement_id': 'G-TEST0001'}}


class PermissionTests(TenantTestCase):
    def test_every_write_denies_users_without_the_permission(self):
        plain_staff = make_user('acme-test-staff', staff=True)
        inactive = manager('acme-test-inactive')
        inactive.is_active = False
        inactive.save()
        not_staff = manager('acme-test-not-staff')
        not_staff.is_staff = False
        not_staff.save()
        script = CustomScript.objects.create(name='ACME-TEST', code='1;')
        integrations_only = manager('acme-test-integrations-only')
        scripts_only = scripter('acme-test-scripts-only')
        cases = [
            (lambda u: services.save_integration('ga4', GA4, None, u), [plain_staff, inactive, not_staff, scripts_only]),
            (lambda u: services.save_consent({'banner_enabled': True, 'banner_text': 'x', 'privacy_url': '',
                                              'reprompt': False}, None, u), [plain_staff, scripts_only]),
            (lambda u: services.create_script(script_data(), u, True), [plain_staff, integrations_only]),
            (lambda u: services.update_script(script.pk, 1, script_data(), u, True), [plain_staff, integrations_only]),
            (lambda u: services.delete_script(script.pk, 1, u), [plain_staff, integrations_only]),
        ]
        for call, users in cases:
            for user in users + [None, AnonymousUser()]:
                with self.subTest(user=getattr(user, 'username', user)), self.assertRaises(PermissionDenied):
                    call(user)
        self.assertEqual(Integration.objects.count(), 0)
        self.assertEqual(CustomScript.objects.get().version, 1)
        self.assertTrue(IntegrationEvent.objects.filter(action='denied').exists())

    def test_entitlement_off_blocks_writes(self):
        set_feature(self.tenant, 'integrations.catalog', False)
        with self.assertLogs('primzel.audit', 'INFO'), self.assertRaises(FeatureDisabled):
            services.save_integration('ga4', GA4, None, manager())
        denied = IntegrationEvent.objects.get(action='denied', object_type='feature')
        self.assertEqual(denied.details['feature'], 'integrations.catalog')
        set_feature(self.tenant, 'integrations.custom_scripts', False)
        with self.assertRaises(FeatureDisabled):
            services.create_script(script_data(), scripter(), True)
        self.assertTrue(IntegrationEvent.objects.filter(
            action='denied', details__feature='integrations.custom_scripts').exists())


class IntegrationWriteTests(TenantTestCase):
    def setUp(self):
        super().setUp()
        self.user = manager()

    def test_create_then_update_bumps_version_and_audits(self):
        row = services.save_integration('ga4', GA4, None, self.user)
        self.assertEqual((row.version, row.enabled, row.config), (1, True, {'measurement_id': 'G-TEST0001'}))
        row = services.save_integration('ga4', {'enabled': False, 'config': GA4['config']}, 1, self.user)
        self.assertEqual(row.version, 2)
        events = list(IntegrationEvent.objects.filter(action='integration_saved').order_by('pk'))
        self.assertEqual([e.details['fields'] for e in events], [['config', 'enabled'], ['enabled']])
        self.assertNotIn('G-TEST0001', str([e.details for e in events]))

    def test_stale_version(self):
        services.save_integration('ga4', GA4, None, self.user)
        for version in (None, '', 0, 2, 'x', True, 1.0):
            with self.subTest(version=version), self.assertRaises(services.StaleError):
                services.save_integration('ga4', GA4, version, self.user)

    def test_invalid_id_is_keyed_by_field(self):
        with self.assertRaises(InvalidData) as caught:
            services.save_integration('ga4', {'enabled': True, 'config': {'measurement_id': 'nope'}}, None, self.user)
        self.assertIn('measurement_id', caught.exception.errors)

    def test_disabled_with_blank_id_saves_empty_config(self):
        row = services.save_integration('ga4', {'enabled': False, 'config': {'measurement_id': ''}}, None, self.user)
        self.assertEqual(row.config, {})

    def test_unknown_provider(self):
        with self.assertRaises(Integration.DoesNotExist):
            services.save_integration('acme-test-unknown', GA4, None, self.user)


class ScriptWriteTests(TenantTestCase):
    def setUp(self):
        super().setUp()
        self.user = scripter()

    def test_create_requires_acknowledgement(self):
        with self.assertRaises(InvalidData) as caught:
            services.create_script(script_data(), self.user, False)
        self.assertIn('acknowledge', caught.exception.errors)

    def test_create_audits_hash_not_code(self):
        script = services.create_script(script_data(), self.user, True)
        event = IntegrationEvent.objects.get(action='script_created')
        self.assertEqual(event.object_id, str(script.pk))
        self.assertEqual(event.details['content_sha256'], hashlib.sha256(script.code.encode()).hexdigest())
        self.assertNotIn('ACME-TEST', str(event.details))

    def test_field_errors(self):
        bad = script_data(name='', kind='src', src_url='http://cdn.example.test/w.js', allowed_hosts=['cdn.example.test'],
                          placement='footer', consent_category='other')
        with self.assertRaises(InvalidData) as caught:
            services.create_script(bad, self.user, True)
        self.assertEqual(set(caught.exception.errors), {'name', 'src_url', 'placement', 'consent_category'})

    def test_src_script_clears_code_and_needs_a_host(self):
        script = services.create_script(script_data(kind='src', code='ignored;',
                                                    src_url='https://cdn.example.test/w.js',
                                                    allowed_hosts=['cdn.example.test']), self.user, True)
        self.assertEqual(script.code, '')
        with self.assertRaises(InvalidData) as caught:
            services.create_script(script_data(kind='src', src_url='https://cdn.example.test/w.js'), self.user, True)
        self.assertIn('allowed_hosts', caught.exception.errors)

    def test_limit(self):
        CustomScript.objects.bulk_create([CustomScript(name='ACME-TEST', code='1;') for _ in range(20)])
        with self.assertRaises(ActionError):
            services.create_script(script_data(), self.user, True)

    def test_update_and_delete_check_version(self):
        script = services.create_script(script_data(), self.user, True)
        with self.assertRaises(services.StaleError):
            services.update_script(script.pk, 2, script_data(name='ACME-TEST 2'), self.user, True)
        script = services.update_script(script.pk, 1, script_data(name='ACME-TEST 2'), self.user, True)
        self.assertEqual((script.name, script.version), ('ACME-TEST 2', 2))
        with self.assertRaises(services.StaleError):
            services.delete_script(script.pk, 1, self.user)
        services.delete_script(script.pk, 2, self.user)
        self.assertFalse(CustomScript.objects.exists())
        self.assertTrue(IntegrationEvent.objects.filter(action='script_deleted').exists())


class ConsentWriteTests(TenantTestCase):
    def test_save_and_reprompt(self):
        user = manager()
        data = {'banner_enabled': True, 'banner_text': 'ACME-TEST cookies', 'privacy_url': '/privacy/',
                'reprompt': False}
        consent = services.save_consent(data, None, user)
        self.assertEqual((consent.version, consent.consent_version), (1, 1))
        consent = services.save_consent(dict(data, reprompt=True), 1, user)
        self.assertEqual((consent.version, consent.consent_version), (2, 2))
        with self.assertRaises(InvalidData) as caught:
            services.save_consent(dict(data, privacy_url='javascript:alert(1)'), 2, user)
        self.assertIn('privacy_url', caught.exception.errors)


class ActiveTagsTests(TenantTestCase):
    def setUp(self):
        super().setUp()
        cache.clear()
        services.save_integration('ga4', GA4, None, manager())
        self.script = services.create_script(script_data(), scripter(), True)

    def test_zones(self):
        general = services.active_tags(self.tenant, zones.GENERAL)
        self.assertEqual([p.key for p, _ in general.integrations], ['ga4'])
        self.assertEqual([s['id'] for s in general.scripts], [self.script.pk])
        checkout = services.active_tags(self.tenant, zones.CHECKOUT)
        self.assertEqual(([p.key for p, _ in checkout.integrations], checkout.scripts), (['ga4'], ()))
        for zone in (zones.PAYMENT, zones.DASHBOARD):
            with self.subTest(zone=zone):
                self.assertFalse(services.active_tags(self.tenant, zone).has_any)

    def test_entitlements_off_render_nothing(self):
        set_feature(self.tenant, 'integrations.catalog', False)
        set_feature(self.tenant, 'integrations.custom_scripts', False)
        self.assertFalse(services.active_tags(self.tenant, zones.GENERAL).has_any)

    def test_rows_invalid_at_render_time_are_skipped(self):
        Integration.objects.filter(provider='ga4').update(config={'measurement_id': '<bad>'})
        CustomScript.objects.filter(pk=self.script.pk).update(code='</script>')
        cache.clear()
        with self.assertLogs('primzel.integrations', 'WARNING'):
            self.assertFalse(services.active_tags(self.tenant, zones.GENERAL).has_any)

    def test_script_with_bad_category_or_placement_is_skipped(self):
        for field, value in (('consent_category', 'acme-bad'), ('placement', 'footer')):
            with self.subTest(field=field):
                CustomScript.objects.filter(pk=self.script.pk).update(**{field: value})
                cache.clear()
                with self.assertLogs('primzel.integrations', 'WARNING'):
                    self.assertEqual(services.active_tags(self.tenant, zones.GENERAL).scripts, ())
                CustomScript.objects.filter(pk=self.script.pk).update(
                    consent_category=self.script.consent_category, placement=self.script.placement)

    def test_bad_privacy_url_is_blanked_at_render_time(self):
        ConsentSettings.objects.update_or_create(pk=1, defaults={'privacy_url': 'javascript:alert(1)'})
        cache.clear()
        with self.assertLogs('primzel.integrations', 'WARNING') as logs:
            consent = services.active_tags(self.tenant, zones.GENERAL).consent
        self.assertEqual(consent['privacy_url'], '')
        self.assertTrue(any('privacy_url_skipped' in line for line in logs.output))

    def test_wrong_schema_tenant_fails_closed(self):
        other = SimpleNamespace(schema_name='acme_test_other')
        with self.assertLogs('primzel.integrations', 'WARNING'):
            self.assertIs(services.active_tags(other, zones.GENERAL), services.EMPTY_TAGS)

    def test_cache_is_per_schema_and_cleared_on_write(self):
        self.assertEqual(services.cache_key(), 'integrations:v1:{}'.format(connection.schema_name))
        services.active_tags(self.tenant, zones.GENERAL)
        self.assertIsNotNone(cache.get(services.cache_key()))
        with self.captureOnCommitCallbacks(execute=True):
            services.save_integration('ga4', {'enabled': False, 'config': GA4['config']}, 1, manager('acme-test-m2'))
        self.assertIsNone(cache.get(services.cache_key()))
        self.assertEqual(services.active_tags(self.tenant, zones.GENERAL).integrations, ())

    def test_consent_defaults_without_a_row(self):
        self.assertFalse(ConsentSettings.objects.exists())
        consent = services.active_tags(self.tenant, zones.GENERAL).consent
        self.assertEqual((consent['banner_enabled'], consent['consent_version']), (True, 1))
