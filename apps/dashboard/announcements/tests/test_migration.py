import importlib

from django.apps import apps as django_apps

from apps.dashboard.announcements.models import AnnouncementBar, AnnouncementMessage
from apps.dashboard.announcements.tests.utils import TenantTestCase, make_bar, make_message

migration = importlib.import_module('apps.dashboard.announcements.migrations.0002_copy_theme_messages')


class CopyThemeMessagesTests(TenantTestCase):
    def test_copies_the_three_theme_messages_for_review(self):
        migration.copy_theme_messages(django_apps, None)
        bar = AnnouncementBar.current()
        self.assertTrue(bar.needs_review)
        self.assertEqual(list(bar.messages.values_list('text', flat=True)), migration.THEME_MESSAGES)

    def test_keeps_an_existing_bar(self):
        bar = make_bar()
        make_message(bar, 'ACME-TEST own')
        migration.copy_theme_messages(django_apps, None)
        self.assertEqual(list(AnnouncementMessage.objects.values_list('text', flat=True)), ['ACME-TEST own'])

    def test_rollback_removes_only_an_unreviewed_bar(self):
        make_bar(needs_review=False)
        migration.remove_unreviewed(django_apps, None)
        self.assertIsNotNone(AnnouncementBar.current())
        AnnouncementBar.objects.update(needs_review=True)
        migration.remove_unreviewed(django_apps, None)
        self.assertIsNone(AnnouncementBar.current())
