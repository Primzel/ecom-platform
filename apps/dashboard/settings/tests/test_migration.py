import importlib

from django.apps import apps as django_apps

from apps.dashboard.settings.models import Setting
from apps.dashboard.settings.tests.utils import TenantTestCase, make_setting

migration = importlib.import_module('apps.dashboard.settings.migrations.0008_keep_one_active_setting')


class KeepOneActiveTests(TenantTestCase):
    """The case with several active rows can't be set up here: the 0009 constraint already forbids it.
    The function handles it with the same queries as the cases below."""

    def run_migration(self):
        migration.keep_one_active(django_apps, None)

    def active_ids(self):
        return list(Setting.objects.filter(is_active=True).values_list('pk', flat=True))

    def test_no_rows_is_fine(self):
        self.run_migration()
        self.assertEqual(Setting.objects.count(), 0)

    def test_newest_row_becomes_active_when_none_is(self):
        make_setting(store_name='ACME-TEST Older', is_active=False)
        newer = make_setting(store_name='ACME-TEST Newer', is_active=False)
        self.run_migration()
        self.assertEqual(self.active_ids(), [newer.pk])
        self.assertEqual(Setting.objects.count(), 2)

    def test_active_row_is_kept_over_a_newer_inactive_one(self):
        active = make_setting()
        make_setting(store_name='ACME-TEST Newer', is_active=False)
        self.run_migration()
        self.assertEqual(self.active_ids(), [active.pk])
        self.assertEqual(Setting.objects.count(), 2)

    def test_invalid_logo_sizes_are_reset(self):
        bad = make_setting()
        good = make_setting(store_name='ACME-TEST Other', is_active=False, logo_size='60x150')
        Setting.objects.filter(pk=bad.pk).update(logo_size='height x width')
        self.run_migration()
        self.assertEqual(Setting.objects.get(pk=bad.pk).logo_size, '100x100')
        self.assertEqual(Setting.objects.get(pk=good.pk).logo_size, '60x150')
