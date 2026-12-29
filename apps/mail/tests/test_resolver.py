from unittest import mock

from django.test import override_settings
from django_tenants.utils import schema_context

from apps.mail.resolver import MailNotConfigured, resolve_config
from apps.mail.tests.helpers import SECRET, TenantTestCase, override, platform_row, store_row

NO_ENV = {'EMAIL_HOST': 'localhost', 'EMAIL_PORT': 25, 'EMAIL_HOST_USER': '', 'EMAIL_HOST_PASSWORD': '',
          'EMAIL_USE_TLS': False, 'EMAIL_USE_SSL': False}


class ResolverTests(TenantTestCase):
    def setUp(self):
        super().setUp()
        override(self, **NO_ENV)

    def test_enabled_store_row_wins(self):
        platform_row()
        store_row()
        config = resolve_config()
        self.assertEqual((config.scope, config.host, config.port, config.security, config.username, config.password,
                          config.public_only, config.from_email),
                         ('store', 'smtp.example.test', 587, 'starttls', 'acme-test-store', SECRET, True, ''))

    def test_disabled_store_row_falls_through_to_platform(self):
        platform_row(security='ssl', port=465)
        store_row(enabled=False)
        config = resolve_config()
        self.assertEqual((config.scope, config.host, config.port, config.security, config.public_only,
                          config.from_email),
                         ('platform', 'relay.example.test', 465, 'ssl', False, 'platform@example.test'))

    def test_falls_through_to_environment(self):
        platform_row(enabled=False)
        with override_settings(EMAIL_HOST='env.example.test', EMAIL_PORT=2525, EMAIL_HOST_USER='acme-test-env',
                               EMAIL_HOST_PASSWORD=SECRET, EMAIL_USE_TLS=True):
            config = resolve_config()
        self.assertEqual((config.scope, config.host, config.port, config.security, config.username, config.password,
                          config.public_only), ('environment', 'env.example.test', 2525, 'starttls',
                                                'acme-test-env', SECRET, False))
        with override_settings(EMAIL_HOST='env.example.test', EMAIL_USE_SSL=True):
            self.assertEqual(resolve_config().security, 'ssl')
        with override_settings(EMAIL_HOST='env.example.test'):
            self.assertEqual(resolve_config().security, 'none')

    def test_nothing_configured(self):
        with self.assertRaises(MailNotConfigured):
            resolve_config()
        platform_row(enabled=False)
        store_row(enabled=False)
        with self.assertRaises(MailNotConfigured):
            resolve_config()
        with override_settings(EMAIL_HOST=''), self.assertRaises(MailNotConfigured):
            resolve_config()

    def test_public_schema_never_reads_store_rows(self):
        store_row()
        with schema_context('public'):
            with mock.patch('apps.dashboard.settings.models.StoreMailSettings.current') as current:
                with self.assertRaises(MailNotConfigured):
                    resolve_config()
                current.assert_not_called()
            platform_row()
            self.assertEqual(resolve_config().scope, 'platform')

    def test_repr_hides_the_password(self):
        store_row()
        config = resolve_config()
        self.assertNotIn(SECRET, repr(config))
        self.assertNotIn(SECRET, str(config))
