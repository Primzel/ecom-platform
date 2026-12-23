from types import SimpleNamespace

from django.contrib.auth import get_user_model
from django.contrib.sessions.backends.signed_cookies import SessionStore
from django.core.exceptions import PermissionDenied
from django_tenants.utils import schema_context

from apps.dashboard.configurable_menu.tests.utils import TenantTestCase
from apps.themes import services
from apps.themes.errors import NotAllowed, PinConflict, SignatureInvalid, VersionExists
from apps.themes.models import TenantThemePin, ThemeVersion
from apps.themes.testing import PARTNER_KEY_ID, ThemeTestMixin, platform_superuser
from apps.themes.tests.helpers import FIXTURE_THEME, copy_fixture_theme


def staff():
    return get_user_model().objects.create(username='acme-test-staff', email='staff@example.test', is_staff=True)


class PlatformServiceTests(ThemeTestMixin, TenantTestCase):
    def test_install_registers_and_caches(self):
        version = self.install_theme(FIXTURE_THEME, approve=False)
        self.assertEqual((version.theme.name, version.version, version.status),
                         ('acme-test-theme', '1.0.0', ThemeVersion.STATUS_INSTALLED))
        self.assertEqual(version.key_id, 'acme-test-key-platform')
        self.assertEqual(len(version.sha256), 64)
        with schema_context('public'), self.assertRaises(VersionExists):
            services.install('acme-test-theme', '1.0.0', user=platform_superuser())

    def test_install_rejects_wrong_tier_key(self):
        self.publish_theme(FIXTURE_THEME, version='2.0.0', key_id=PARTNER_KEY_ID)
        with schema_context('public'), self.assertRaises(SignatureInvalid), \
                self.assertLogs('primzel.audit') as logs:
            services.install('acme-test-theme', '2.0.0', user=platform_superuser())
        self.assertIn('action=install theme=acme-test-theme version=2.0.0', logs.output[-1])
        self.assertIn('result=error', logs.output[-1])
        self.assertFalse(ThemeVersion.objects.filter(version='2.0.0').exists())

    def test_unsigned_package_is_never_opened(self):
        from unittest import mock
        from apps.themes.store import get_store
        get_store().put('acme-test-theme', '4.0.0', b'ACME-TEST not a zip', b'{"key_id": "acme-test-key-x"}')
        with schema_context('public'), mock.patch('apps.themes.services.read_package') as read, \
                self.assertRaises(SignatureInvalid), self.assertLogs('primzel.audit'):
            services.install('acme-test-theme', '4.0.0', user=platform_superuser())
        read.assert_not_called()

    def test_platform_functions_need_public_superuser(self):
        version = self.install_theme(FIXTURE_THEME)
        users = [None, SimpleNamespace(pk=1, is_authenticated=False, is_active=True, is_superuser=True),
                 SimpleNamespace(pk=2, is_authenticated=True, is_active=False, is_superuser=True),
                 SimpleNamespace(pk=3, is_authenticated=True, is_active=True, is_superuser=False, is_staff=True)]
        with schema_context('public'):
            for user in users:
                for call in (lambda: services.install('acme-test-theme', '9.0.0', user=user),
                             lambda: services.approve(version, user=user),
                             lambda: services.revoke(version, user=user),
                             lambda: services.allow(self.tenant, version.theme, user=user)):
                    with self.subTest(user=user), self.assertLogs('primzel.audit') as logs, \
                            self.assertRaises(PermissionDenied):
                        call()
                    self.assertIn('result=denied', logs.output[0])
        # A store's own superuser, on the store's schema, is not a platform admin.
        with self.assertRaises(PermissionDenied), self.assertLogs('primzel.audit'):
            services.approve(version, user=platform_superuser())

    def test_revoke_refused_while_pinned(self):
        version = self.install_theme(FIXTURE_THEME, tenant=self.tenant)
        services.pin(version, user=staff(), lock_version=None)
        with schema_context('public'), self.assertRaises(PinConflict) as raised:
            services.revoke(version, user=platform_superuser())
        self.assertIn('1 store(s)', str(raised.exception))
        self.assertNotIn('ACME-TEST', str(raised.exception))
        with schema_context('public'), self.assertRaises(PinConflict):
            services.disallow(self.tenant, version.theme, user=platform_superuser())


class TenantServiceTests(ThemeTestMixin, TenantTestCase):
    def setUp(self):
        self.user = staff()
        self.v1 = self.install_theme(FIXTURE_THEME, tenant=self.tenant)
        self.v2 = self.install_theme(FIXTURE_THEME, version='1.1.0', tenant=self.tenant)

    def test_pin_and_rollback(self):
        pin = services.pin(self.v1, user=self.user, lock_version=None)
        self.assertEqual((pin.version_id, pin.previous_version_id, pin.lock_version), (self.v1.pk, None, 1))
        pin = services.pin(self.v2, user=self.user, lock_version=1)
        self.assertEqual((pin.version_id, pin.previous_version_id, pin.lock_version), (self.v2.pk, self.v1.pk, 2))
        pin = services.rollback(user=self.user, lock_version=2)
        self.assertEqual((pin.version_id, pin.previous_version_id), (self.v1.pk, self.v2.pk))

    def test_stale_lock_version(self):
        services.pin(self.v1, user=self.user, lock_version=None)
        with self.assertRaises(PinConflict):
            services.pin(self.v2, user=self.user, lock_version=None)
        with self.assertRaises(PinConflict):
            services.pin(self.v2, user=self.user, lock_version=7)

    def test_only_approved_and_allowed_versions(self):
        unapproved = self.install_theme(FIXTURE_THEME, version='1.2.0', tenant=self.tenant, approve=False)
        not_allowed = self.install_theme(copy_fixture_theme('acme-test-other'))
        for version in (unapproved, not_allowed):
            with self.subTest(version=str(version)), self.assertRaises(NotAllowed), self.assertLogs('primzel.audit'):
                services.pin(version, user=self.user, lock_version=None)
        self.assertFalse(TenantThemePin.objects.exists())

    def test_tenant_functions_need_staff(self):
        customer = get_user_model().objects.create(username='acme-test-customer', email='c@example.test')
        for user in (None, customer):
            with self.subTest(user=user), self.assertRaises(PermissionDenied), self.assertLogs('primzel.audit'):
                services.pin(self.v1, user=user, lock_version=None)

    def test_preview(self):
        request = SimpleNamespace(user=self.user, session=SessionStore())
        services.start_preview(request, self.v2)
        self.assertEqual(request.session[services.PREVIEW_SESSION_KEY], self.v2.pk)
        services.end_preview(request)
        self.assertNotIn(services.PREVIEW_SESSION_KEY, request.session)

    def test_audit_lines_carry_no_personal_data(self):
        with self.assertLogs('primzel.audit') as logs:
            services.pin(self.v1, user=self.user, lock_version=None)
        self.assertIn('action=pin theme=acme-test-theme version=1.0.0', logs.output[0])
        self.assertIn(f'user_id={self.user.pk}', logs.output[0])
        self.assertNotIn('example.test', logs.output[0])
