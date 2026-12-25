import json
import shutil
import tempfile
from pathlib import Path

from django.core.exceptions import ImproperlyConfigured
from django.test import override_settings
from django_tenants.utils import schema_context

from apps.dashboard.configurable_menu.tests.utils import TenantTestCase
from apps.themes import services, store_signing
from apps.themes.cache import get_cache
from apps.themes.errors import NotAllowed, SignatureInvalid
from apps.themes.models import Theme, ThemeVersion
from apps.themes.package import build_package, digest, sha256
from apps.themes.signing import generate_keypair, sign, verify
from apps.themes.store import get_store
from apps.themes.testing import PARTNER_KEY_ID, PLATFORM_KEY_ID, STORE_KEY_ID, ThemeTestMixin, platform_superuser
from apps.themes.tests.helpers import copy_fixture_theme
from apps.themes.tests.test_store_models import make_other_tenant, make_store_theme


def tiered_source(name, tier):
    source = copy_fixture_theme(name)
    manifest = json.loads((source / 'theme.json').read_text())
    manifest['tier'] = tier
    (source / 'theme.json').write_text(json.dumps(manifest))
    return source


class StoreSigningTests(ThemeTestMixin, TenantTestCase):
    def tmp_dir(self):
        folder = Path(tempfile.mkdtemp(prefix='acme-test-'))
        self.addCleanup(shutil.rmtree, folder, ignore_errors=True)
        return folder

    def test_key_that_does_not_match_the_trusted_public_key_is_refused(self):
        other_private, _ = generate_keypair()
        wrong = self.tmp_dir() / 'wrong.pem'
        wrong.write_bytes(other_private)
        with override_settings(THEME_STORE_SIGNING_KEY_FILE=str(wrong)), \
                self.assertRaises(ImproperlyConfigured) as raised:
            store_signing.sign_store_package(b'ACME-TEST package')
        self.assertIn('does not match the trusted public key', str(raised.exception))

    def test_dev_release_refuses_a_store_manifest(self):
        from apps.themes.management.commands.theme import Command
        from apps.themes.errors import ThemeError
        with self.assertRaises(ThemeError):
            Command()._dev_release(tiered_source('acme-test-store-f', 'store'), b'', None)
    def package_of(self, name, tier):
        manifest, package = build_package(tiered_source(name, tier))
        return manifest, package

    def test_store_key_signs_a_store_package_the_cache_accepts(self):
        manifest, package = self.package_of('acme-test-store-a', 'store')
        signature = store_signing.sign_store_package(package)
        self.assertEqual(verify(signature, digest(package), expected_tier='store'), STORE_KEY_ID)
        get_store().put(manifest.name, manifest.version, package, signature)
        with schema_context('public'):
            theme = make_store_theme(self.tenant, manifest.name)
            version = ThemeVersion.objects.create(theme=theme, version=manifest.version, manifest=manifest.as_dict(),
                                                  sha256=sha256(package), key_id=STORE_KEY_ID)
            self.assertTrue((get_cache().ensure(version) / 'theme.json').is_file())

    def test_store_key_cannot_sign_other_tiers(self):
        _, package = self.package_of('acme-test-store-b', 'platform')
        signature = store_signing.sign_store_package(package)
        for tier in ('platform', 'partner'):
            with self.subTest(tier=tier), self.assertRaises(SignatureInvalid):
                verify(signature, digest(package), expected_tier=tier)

    def test_platform_key_signing_a_store_manifest_is_refused_at_install_and_cache(self):
        manifest, package = self.package_of('acme-test-store-c', 'store')
        get_store().put(manifest.name, manifest.version, package,
                        sign(self._theme_keys[PLATFORM_KEY_ID], PLATFORM_KEY_ID, digest(package)))
        with schema_context('public'), self.assertRaises((NotAllowed, SignatureInvalid)), \
                self.assertLogs('primzel.audit') as logs:
            services.install(manifest.name, manifest.version, user=platform_superuser())
        self.assertIn('result=error', logs.output[-1])
        self.assertFalse(ThemeVersion.objects.filter(theme__name=manifest.name).exists())
        with schema_context('public'):
            theme = make_store_theme(self.tenant, manifest.name)
            version = ThemeVersion.objects.create(theme=theme, version=manifest.version, manifest=manifest.as_dict(),
                                                  sha256=sha256(package), key_id=PLATFORM_KEY_ID)
            with self.assertRaises(SignatureInvalid), self.assertLogs('primzel.audit'):
                get_cache().ensure(version)

    def test_store_key_signing_a_platform_manifest_is_refused_at_install_and_cache(self):
        manifest, package = self.package_of('acme-test-store-d', 'platform')
        get_store().put(manifest.name, manifest.version, package, store_signing.sign_store_package(package))
        with schema_context('public'), self.assertRaises(SignatureInvalid), self.assertLogs('primzel.audit'):
            services.install(manifest.name, manifest.version, user=platform_superuser())
        self.assertFalse(ThemeVersion.objects.filter(theme__name=manifest.name).exists())
        with schema_context('public'):
            theme = Theme.objects.create(name=manifest.name, display_name='ACME-TEST', tier=Theme.TIER_PLATFORM)
            version = ThemeVersion.objects.create(theme=theme, version=manifest.version, manifest=manifest.as_dict(),
                                                  sha256=sha256(package), key_id=STORE_KEY_ID)
            with self.assertRaises(SignatureInvalid), self.assertLogs('primzel.audit'):
                get_cache().ensure(version)

    def test_install_refuses_a_store_package_even_from_the_store_key(self):
        manifest, package = self.package_of('acme-test-store-e', 'store')
        get_store().put(manifest.name, manifest.version, package, store_signing.sign_store_package(package))
        with schema_context('public'), self.assertRaises(NotAllowed) as raised, \
                self.assertLogs('primzel.audit') as logs:
            services.install(manifest.name, manifest.version, user=platform_superuser())
        self.assertEqual(str(raised.exception), 'Store themes are installed only through the upload pipeline.')
        self.assertIn('result=error', logs.output[-1])
        self.assertFalse(Theme.objects.filter(name=manifest.name).exists())

    def test_misconfigured_key_raises_and_signs_nothing(self):
        other_file = self.tmp_dir() / 'missing.pem'
        cases = {
            'empty id': dict(THEME_STORE_SIGNING_KEY_ID=''),
            'unknown id': dict(THEME_STORE_SIGNING_KEY_ID='acme-test-key-unknown'),
            'platform tier id': dict(THEME_STORE_SIGNING_KEY_ID=PLATFORM_KEY_ID),
            'partner tier id': dict(THEME_STORE_SIGNING_KEY_ID=PARTNER_KEY_ID),
            'missing file': dict(THEME_STORE_SIGNING_KEY_FILE=str(other_file)),
            'empty path': dict(THEME_STORE_SIGNING_KEY_FILE=''),
        }
        for label, overrides in cases.items():
            with self.subTest(label), override_settings(**overrides), self.assertRaises(ImproperlyConfigured):
                store_signing.sign_store_package(b'ACME-TEST package')

    def test_unreadable_key_content_is_refused_without_leaking_it(self):
        bad = self.tmp_dir() / 'bad.pem'
        bad.write_bytes(b'ACME-TEST-NOT-A-KEY-SECRET')
        with override_settings(THEME_STORE_SIGNING_KEY_FILE=str(bad)), self.assertRaises(ImproperlyConfigured) as raised:
            store_signing.sign_store_package(b'ACME-TEST package')
        self.assertNotIn('ACME-TEST-NOT-A-KEY-SECRET', str(raised.exception))

    def test_key_file_is_read_on_each_call(self):
        key_file = Path(self._store_key_file)
        original = key_file.read_bytes()
        try:
            key_file.write_bytes(b'')
            with self.assertRaises(ImproperlyConfigured):
                store_signing.sign_store_package(b'ACME-TEST package')
        finally:
            key_file.write_bytes(original)
        store_signing.sign_store_package(b'ACME-TEST package')


class StoreRegistryGuardTests(ThemeTestMixin, TenantTestCase):
    def setUp(self):
        with schema_context('public'):
            self.other = make_other_tenant()
            self.theme = make_store_theme(self.tenant, 'acme-test-guarded')
            self.version = ThemeVersion.objects.create(theme=self.theme, version='1.0.0', manifest={}, sha256='0' * 64,
                                                       key_id=STORE_KEY_ID, status=ThemeVersion.STATUS_SUBMITTED)

    def tearDown(self):
        with schema_context('public'):
            self.other.delete(force_drop=True)

    def test_approve_refuses_store_versions(self):
        with schema_context('public'), self.assertRaises(NotAllowed), self.assertLogs('primzel.audit') as logs:
            services.approve(self.version, user=platform_superuser())
        self.assertIn('result=denied', logs.output[-1])
        self.version.refresh_from_db()
        self.assertEqual(self.version.status, ThemeVersion.STATUS_SUBMITTED)

    def test_allow_refuses_a_store_theme_for_another_tenant(self):
        with schema_context('public'):
            with self.assertRaises(NotAllowed), self.assertLogs('primzel.audit') as logs:
                services.allow(self.other, self.theme, user=platform_superuser())
            self.assertIn('action=allow theme=acme-test-guarded', logs.output[-1])
            self.assertIn('result=denied', logs.output[-1])
            self.assertFalse(self.theme.allowances.filter(tenant=self.other).exists())

    def test_allow_accepts_a_store_theme_for_its_owner(self):
        with schema_context('public'), self.assertLogs('primzel.audit'):
            services.allow(self.tenant, self.theme, user=platform_superuser())
            self.assertTrue(self.theme.allowances.filter(tenant=self.tenant).exists())


class StoreCrossTenantTests(ThemeTestMixin, TenantTestCase):
    def setUp(self):
        with schema_context('public'):
            self.other = make_other_tenant()
            self.theme = make_store_theme(self.tenant, 'acme-test-guarded')
            self.version = ThemeVersion.objects.create(theme=self.theme, version='1.0.0', manifest={}, sha256='0' * 64,
                                                       key_id=STORE_KEY_ID, status=ThemeVersion.STATUS_APPROVED)

    def tearDown(self):
        with schema_context('public'):
            self.other.delete(force_drop=True)

    def test_admin_pin_refuses_another_tenants_store_version(self):
        from apps.themes.models import TenantThemeAllowance, TenantThemePin
        with schema_context('public'):
            with self.assertRaises(NotAllowed), self.assertLogs('primzel.audit') as logs:
                services.admin_pin(self.other, self.version, user=platform_superuser())
            self.assertIn('result=denied', logs.output[-1])
            self.assertFalse(TenantThemeAllowance.objects.filter(tenant=self.other).exists())
            self.assertFalse(TenantThemePin.objects.filter(tenant=self.other).exists())

    def test_admin_pin_works_for_the_owner(self):
        from unittest import mock
        with schema_context('public'), mock.patch('apps.themes.services.get_cache'), \
                self.assertLogs('primzel.audit'):
            pin = services.admin_pin(self.tenant, self.version, user=platform_superuser())
        self.assertEqual(pin.version_id, self.version.pk)

    def test_legacy_name_never_resolves_to_a_store_theme(self):
        from apps.themes.resolver import newest_approved, pinned_theme
        from apps.themes.models import TenantThemePin
        with schema_context('public'):
            self.assertIsNone(newest_approved('acme-test-guarded'))
            self.other.template_dir_name = 'acme-test-guarded'
            self.assertIsNone(pinned_theme(self.other))
            self.other.save()
            with self.assertLogs('primzel.audit'):
                services.migrate_legacy(user=platform_superuser())
            self.assertFalse(TenantThemePin.objects.filter(tenant=self.other).exists())

    def test_allowance_form_refuses_another_tenants_store_theme(self):
        from apps.themes.admin import AllowanceForm
        form = AllowanceForm(data={'tenant': self.other.pk, 'theme': self.theme.pk})
        with schema_context('public'):
            self.assertFalse(form.is_valid())
        form = AllowanceForm(data={'tenant': self.tenant.pk, 'theme': self.theme.pk})
        with schema_context('public'):
            self.assertTrue(form.is_valid(), form.errors)
