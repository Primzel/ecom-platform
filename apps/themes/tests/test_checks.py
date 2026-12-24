"""System checks that read the theme registry. All data is obviously fake (ACME-TEST)."""
from unittest import mock

from django.db import OperationalError
from django.test import TestCase

from apps.themes.checks import check_reserved_store_names
from apps.themes.models import Theme


class ReservedStoreNameCheckTests(TestCase):
    def test_warns_for_non_store_theme_with_store_prefix(self):
        self.assertEqual(check_reserved_store_names(), [])
        Theme.objects.create(name='s9999-acme-test', display_name='ACME-TEST', tier=Theme.TIER_PLATFORM)
        warnings = check_reserved_store_names()
        self.assertEqual([w.id for w in warnings], ['themes.W003'])
        self.assertIn('s9999-acme-test', warnings[0].msg)

    def test_lookalikes_are_fine(self):
        Theme.objects.create(name='sx-acme-test', display_name='ACME-TEST', tier=Theme.TIER_PARTNER)
        Theme.objects.create(name='shop-acme-test', display_name='ACME-TEST', tier=Theme.TIER_PLATFORM)
        self.assertEqual(check_reserved_store_names(), [])

    def test_runs_only_with_database_checks(self):
        # It reads the registry, so it runs at migrate or `check --database default`, never in a plain `check`.
        from django.core import checks
        self.assertIn(checks.Tags.database, getattr(check_reserved_store_names, 'tags', ()))
        Theme.objects.create(name='s9998-acme-test', display_name='ACME-TEST', tier=Theme.TIER_PLATFORM)
        self.assertNotIn('themes.W003', [m.id for m in checks.run_checks()])
        self.assertIn('themes.W003', [m.id for m in checks.run_checks(databases=['default'])])

    def test_unreadable_database_is_an_error_when_databases_are_checked(self):
        # The release gate must fail, not pass, when it can't read the registry; no connection details in the message.
        with mock.patch('django.db.connection.introspection.table_names',
                        side_effect=OperationalError('could not connect to server: acme-test-db.example.test')):
            errors = check_reserved_store_names(databases=['default'])
        self.assertEqual([e.id for e in errors], ['themes.E003'])
        self.assertIn('OperationalError', errors[0].msg)
        self.assertNotIn('example.test', errors[0].msg + (errors[0].hint or ''))

    def test_query_failure_is_an_error_when_databases_are_checked(self):
        with mock.patch.object(Theme.objects, 'exclude', side_effect=OperationalError('acme-test failure')):
            errors = check_reserved_store_names(databases=['default'])
        self.assertEqual([e.id for e in errors], ['themes.E003'])

    def test_without_databases_nothing_is_read(self):
        with mock.patch('django.db.connection.introspection.table_names', side_effect=OperationalError('x')):
            self.assertEqual(check_reserved_store_names(databases=None), [])
