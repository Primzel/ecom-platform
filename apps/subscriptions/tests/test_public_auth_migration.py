"""Migration 0004 creates the shared auth tables on the public schema when they are missing.

The fresh test database already has them, so the creation path is exercised on a throwaway schema.
"""
import importlib

from django.db import connection
from django.db.migrations.loader import MigrationLoader

from apps.subscriptions.tests.utils import SubscriptionTestCase

MIGRATION = 'apps.subscriptions.migrations.0004_public_auth_tables'
PROBE_SCHEMA = 'acme_test_auth_probe'
AUTH_TABLES = {'django_content_type', 'auth_permission', 'auth_group', 'auth_group_permissions', 'auth_user',
               'auth_user_groups', 'auth_user_user_permissions', 'django_session', 'django_admin_log'}


def historical_apps():
    loader = MigrationLoader(connection)
    return loader.project_state(('subscriptions', '0004_public_auth_tables')).apps


class PublicAuthTablesMigrationTests(SubscriptionTestCase):
    def setUp(self):
        super().setUp()
        self.migration = importlib.import_module(MIGRATION)
        self.apps = historical_apps()
        self.addCleanup(connection.set_tenant, self.tenant)

    def _tables(self):
        return set(connection.introspection.table_names())

    def _use_probe_schema(self):
        with connection.cursor() as cursor:
            cursor.execute('CREATE SCHEMA {}'.format(connection.ops.quote_name(PROBE_SCHEMA)))
        self.addCleanup(self._drop_probe_schema)
        connection.set_schema(PROBE_SCHEMA)

    def _drop_probe_schema(self):
        connection.set_schema_to_public()
        with connection.cursor() as cursor:
            cursor.execute('DROP SCHEMA IF EXISTS {} CASCADE'.format(connection.ops.quote_name(PROBE_SCHEMA)))

    def test_depends_on_the_latest_auth_migrations(self):
        dependencies = set(self.migration.Migration.dependencies)
        for dependency in (('auth', '0012_alter_user_first_name_max_length'),
                           ('contenttypes', '0002_remove_content_type_name'), ('sessions', '0001_initial'),
                           ('admin', '0003_logentry_add_action_flag_choices'),
                           ('subscriptions', '0003_event_tier_edited')):
            with self.subTest(dependency=dependency):
                self.assertIn(dependency, dependencies)

    def test_reverse_is_a_noop(self):
        operation = self.migration.Migration.operations[0]
        self.assertIs(operation.reverse_code, self.migration.migrations.RunPython.noop)

    def test_noop_on_public_when_tables_exist(self):
        connection.set_schema_to_public()
        self.assertLessEqual(AUTH_TABLES, self._tables())
        with connection.schema_editor() as editor:
            created = self.migration.forwards(self.apps, editor)
        self.assertEqual(created, [])

    def test_skipped_on_a_store_schema(self):
        self._use_probe_schema()
        with connection.schema_editor() as editor:
            created = self.migration.forwards(self.apps, editor)
        self.assertEqual(created, [])
        self.assertFalse(AUTH_TABLES & self._tables())

    def test_creates_missing_tables_on_the_target_schema(self):
        self._use_probe_schema()
        self.assertFalse(AUTH_TABLES & self._tables())
        with connection.schema_editor() as editor:
            created = self.migration.create_missing_auth_tables(self.apps, editor, PROBE_SCHEMA)
        self.assertEqual(set(created), AUTH_TABLES)
        self.assertLessEqual(AUTH_TABLES, self._tables())
        # Running again changes nothing.
        with connection.schema_editor() as editor:
            self.assertEqual(self.migration.create_missing_auth_tables(self.apps, editor, PROBE_SCHEMA), [])

    def test_creates_a_missing_m2m_table_when_the_base_table_exists(self):
        self._use_probe_schema()
        with connection.schema_editor() as editor:
            self.migration.create_missing_auth_tables(self.apps, editor, PROBE_SCHEMA)
        with connection.cursor() as cursor:
            cursor.execute('DROP TABLE auth_user_groups')
        with connection.schema_editor() as editor:
            created = self.migration.create_missing_auth_tables(self.apps, editor, PROBE_SCHEMA)
        self.assertEqual(created, ['auth_user_groups'])
        self.assertIn('auth_user_groups', self._tables())

    def test_refuses_when_m2m_table_exists_without_its_base_table(self):
        self._use_probe_schema()
        with connection.cursor() as cursor:
            cursor.execute('CREATE TABLE auth_user_groups (id integer)')
        with connection.schema_editor() as editor, self.assertRaises(RuntimeError):
            self.migration.create_missing_auth_tables(self.apps, editor, PROBE_SCHEMA)

    def test_refuses_when_the_connection_is_on_another_schema(self):
        connection.set_schema_to_public()
        with connection.schema_editor() as editor, self.assertRaises(RuntimeError):
            self.migration.create_missing_auth_tables(self.apps, editor, PROBE_SCHEMA)
