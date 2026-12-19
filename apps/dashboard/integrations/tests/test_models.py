from apps.dashboard.integrations.models import (AppendOnlyError, ConsentSettings, CustomScript, Integration,
                                                IntegrationEvent)
from apps.dashboard.integrations.tests.utils import TenantTestCase


class IntegrationEventTests(TenantTestCase):
    def setUp(self):
        super().setUp()
        self.event = IntegrationEvent.objects.create(action='integration_saved', object_type='integration',
                                                     object_id='ga4', actor_user_id=1, details={'fields': []})

    def test_save_of_existing_row_is_refused(self):
        self.event.action = 'edited'
        with self.assertRaises(AppendOnlyError):
            self.event.save()

    def test_delete_is_refused(self):
        with self.assertRaises(AppendOnlyError):
            self.event.delete()

    def test_queryset_update_and_delete_are_refused(self):
        with self.assertRaises(AppendOnlyError):
            IntegrationEvent.objects.update(action='edited')
        with self.assertRaises(AppendOnlyError):
            IntegrationEvent.objects.all().delete()
        self.assertEqual(IntegrationEvent.objects.get().action, 'integration_saved')


class ConsentSettingsTests(TenantTestCase):
    def test_current_returns_unsaved_defaults_without_writing(self):
        settings = ConsentSettings.current()
        self.assertIsNone(settings.pk)
        self.assertTrue(settings.banner_enabled)
        self.assertEqual(settings.consent_version, 1)
        self.assertEqual(ConsentSettings.objects.count(), 0)

    def test_current_returns_the_saved_row(self):
        ConsentSettings.objects.create(pk=1, banner_enabled=False)
        self.assertFalse(ConsentSettings.current().banner_enabled)


class DefaultsTests(TenantTestCase):
    def test_new_rows_start_at_version_1_and_disabled(self):
        integration = Integration.objects.create(provider='ga4')
        script = CustomScript.objects.create(name='ACME-TEST', placement='head', kind='inline', code='1;')
        self.assertEqual((integration.version, integration.enabled), (1, False))
        self.assertEqual((script.version, script.enabled), (1, False))
