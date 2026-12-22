"""Sandbox seeder settings are read from the environment and default to off."""
import importlib
from unittest import mock

from django.test import SimpleTestCase

import e_store_primzel.settings.sandbox as sandbox_settings


def load(**env):
    with mock.patch.dict('os.environ', env, clear=True):
        return importlib.reload(sandbox_settings)


class SandboxSettingsTests(SimpleTestCase):
    def tearDown(self):
        importlib.reload(sandbox_settings)

    def test_off_and_empty_by_default(self):
        module = load()
        self.assertFalse(module.SANDBOX_SEED_ALLOWED)
        self.assertEqual(module.SANDBOX_SEED_SCHEMAS, [])

    def test_default_hosts_are_local_only(self):
        self.assertEqual(load().SANDBOX_SEED_DB_HOSTS, ['localhost', '127.0.0.1', '::1', 'psql.primzel.com'])

    def test_read_from_environment(self):
        module = load(SANDBOX_SEED_ALLOWED='true', SANDBOX_SEED_SCHEMAS='Acme_Test, acme_two',
                      SANDBOX_SEED_DB_HOSTS='db.acme-test.invalid')
        self.assertTrue(module.SANDBOX_SEED_ALLOWED)
        self.assertEqual(module.SANDBOX_SEED_SCHEMAS, ['acme_test', 'acme_two'])
        self.assertEqual(module.SANDBOX_SEED_DB_HOSTS, ['db.acme-test.invalid'])

    def test_unrecognised_flag_value_stays_off(self):
        self.assertFalse(load(SANDBOX_SEED_ALLOWED='maybe').SANDBOX_SEED_ALLOWED)
