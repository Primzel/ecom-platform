import os
from unittest import mock

from django.test import SimpleTestCase

from e_store_primzel.settings.env_utils import env_bool, env_list


class EnvSettingsTests(SimpleTestCase):
    def test_env_list_is_empty_by_default(self):
        with mock.patch.dict(os.environ, {}, clear=True):
            self.assertEqual(env_list('PLATFORM_ADMIN_HOSTS'), [])

    def test_env_list_splits_and_normalises(self):
        with mock.patch.dict(os.environ, {'PLATFORM_ADMIN_HOSTS': ' Admin.Example.TEST, ,acme-test.example.test '}):
            self.assertEqual(env_list('PLATFORM_ADMIN_HOSTS'), ['admin.example.test', 'acme-test.example.test'])

    def test_env_bool(self):
        for value, expected in (('true', True), ('1', True), ('False', False), ('0', False)):
            with self.subTest(value=value), mock.patch.dict(os.environ, {'SESSION_COOKIE_SECURE': value}):
                self.assertIs(env_bool('SESSION_COOKIE_SECURE', not expected), expected)
        for value in ('', 'maybe'):
            with self.subTest(value=value), mock.patch.dict(os.environ, {'SESSION_COOKIE_SECURE': value}):
                self.assertIs(env_bool('SESSION_COOKIE_SECURE', True), True)
