import io
import json
import shutil
import stat
import tempfile
from pathlib import Path

from django.conf import settings
from django.core.management import CommandError, call_command
from django.test import override_settings
from django_tenants.utils import schema_context

from apps.dashboard.configurable_menu.tests.utils import TenantTestCase
from apps.themes.models import TenantThemePin, ThemeVersion
from apps.themes.store import get_store
from apps.themes.testing import PLATFORM_KEY_ID, ThemeTestMixin
from apps.themes.tests.helpers import FIXTURE_THEME


def run(*args):
    out = io.StringIO()
    call_command('theme', *args, stdout=out, stderr=io.StringIO())
    return out.getvalue()


class CommandTests(ThemeTestMixin, TenantTestCase):
    def setUp(self):
        self.tmp = Path(tempfile.mkdtemp(prefix='acme-test-cmd-'))
        self.key = self.tmp / 'platform.pem'
        self.key.write_bytes(self._theme_keys[PLATFORM_KEY_ID])

    def test_keygen(self):
        out = run('keygen', '--key-id', 'acme-test-key-new', '--tier', 'partner', '--out', str(self.tmp / 'k.pem'))
        self.assertEqual(stat.S_IMODE((self.tmp / 'k.pem').stat().st_mode), 0o600)
        trusted = json.loads(out.strip().splitlines()[-1])
        self.assertEqual(trusted['acme-test-key-new']['tier'], 'partner')
        self.assertNotIn('PRIVATE KEY', out)
        with self.assertRaises(CommandError):
            run('keygen', '--key-id', 'x', '--tier', 'partner', '--out', str(self.tmp / 'k.pem'))

    def test_keygen_store_tier(self):
        out = run('keygen', '--key-id', 'acme-test-key-store', '--tier', 'store', '--out', str(self.tmp / 's.pem'))
        self.assertEqual(stat.S_IMODE((self.tmp / 's.pem').stat().st_mode), 0o600)
        trusted = json.loads(out.strip().splitlines()[-1])
        self.assertEqual(trusted['acme-test-key-store']['tier'], 'store')
        self.assertNotIn('PRIVATE KEY', out)

    def test_keygen_store_key_signs_store_packages(self):
        # Round trip: the generated key, configured as the deployment configures it, signs a store package that
        # verifies as tier "store" and as nothing else.
        from apps.themes.errors import SignatureInvalid
        from apps.themes.package import digest
        from apps.themes.signing import verify
        from apps.themes.store_signing import sign_store_package
        key_file = self.tmp / 'keys' / 'store.pem'
        out = run('keygen', '--key-id', 'acme-test-key-store', '--tier', 'store', '--out', str(key_file))
        self.assertEqual(stat.S_IMODE((self.tmp / 'keys').stat().st_mode), 0o700)
        trusted = json.loads(out.strip().splitlines()[-1])
        package = b'ACME-TEST store package bytes'
        with override_settings(THEME_TRUSTED_KEYS={**settings.THEME_TRUSTED_KEYS, **trusted},
                               THEME_STORE_SIGNING_KEY_ID='acme-test-key-store',
                               THEME_STORE_SIGNING_KEY_FILE=str(key_file)):
            signature = sign_store_package(package)
            self.assertEqual(verify(signature, digest(package), expected_tier='store'), 'acme-test-key-store')
            with self.assertRaises(SignatureInvalid):
                verify(signature, digest(package), expected_tier='platform')

    def test_keygen_refuses_bad_key_ids(self):
        for key_id in ('', 'acme test', 'acme/test', '../acme-test', 'a' * 65, 'acme-test\n'):
            with self.subTest(key_id=key_id), self.assertRaises(CommandError):
                run('keygen', '--key-id', key_id, '--tier', 'store', '--out', str(self.tmp / 'bad.pem'))
        self.assertFalse((self.tmp / 'bad.pem').exists())

    def test_build_publish_install_approve(self):
        run('build', str(FIXTURE_THEME), '--out', str(self.tmp / 'theme.zip'))
        self.assertTrue((self.tmp / 'theme.zip').is_file())
        run('publish', str(FIXTURE_THEME), '--key', str(self.key), '--key-id', PLATFORM_KEY_ID, '--version', '3.0.0')
        self.assertTrue(get_store().exists('acme-test-theme', '3.0.0'))
        run('install', 'acme-test-theme', '3.0.0')
        run('approve', 'acme-test-theme', '3.0.0')
        with schema_context('public'):
            version = ThemeVersion.objects.get(theme__name='acme-test-theme', version='3.0.0')
        self.assertTrue(version.is_approved)
        with self.assertRaises(CommandError):
            run('publish', str(FIXTURE_THEME), '--key', str(self.key), '--key-id', PLATFORM_KEY_ID, '--version', '3.0.0')

    def test_migrate_legacy_is_idempotent(self):
        version = self.install_theme(FIXTURE_THEME)
        with schema_context('public'):
            type(self.tenant).objects.filter(pk=self.tenant.pk).update(template_dir_name='acme-test-theme')
        self.assertIn('Pinned 1 store(s); 0 already pinned', run('migrate-legacy'))
        self.assertIn('Pinned 0 store(s); 1 already pinned', run('migrate-legacy'))
        self.assertEqual(TenantThemePin.objects.get(tenant=self.tenant).version_id, version.pk)

    def test_warm(self):
        version = self.install_theme(FIXTURE_THEME)
        with schema_context('public'):
            TenantThemePin.objects.create(tenant=self.tenant, version=version)
        shutil.rmtree(settings.THEME_CACHE_DIR)
        self.assertIn('Warmed 1 theme version(s); 0 failed.', run('warm'))
        self.assertTrue((Path(settings.THEME_CACHE_DIR) / 'acme-test-theme/1.0.0/.ok').is_file())

    def test_dev_once_publishes_dev_versions_and_pins(self):
        base = self.tmp / 'project'
        shutil.copytree(FIXTURE_THEME, base / 'themes' / 'acme-test-theme')
        shutil.copy(Path(settings.BASE_DIR) / 'VERSION', base / 'VERSION')
        with override_settings(BASE_DIR=str(base), THEME_TRUST_DEV_KEY=True,
                               THEME_DEV_KEY_FILE=str(self.tmp / 'dev-key')):
            out = run('dev', 'acme-test-theme', '--schema', self.tenant.schema_name, '--once')
            self.assertIn('published acme-test-theme@1.0.0-dev.1', out)
            (base / 'themes/acme-test-theme/templates/acme_test/hello.html').write_text('ACME-TEST changed')
            out = run('dev', 'acme-test-theme', '--schema', self.tenant.schema_name, '--once')
            self.assertIn('published acme-test-theme@1.0.0-dev.2', out)
        self.assertEqual(TenantThemePin.objects.get(tenant=self.tenant).version.version, '1.0.0-dev.2')
        self.assertEqual(stat.S_IMODE((self.tmp / 'dev-key').stat().st_mode), 0o600)

    def test_dev_refuses_without_dev_key_trust(self):
        with override_settings(THEME_TRUST_DEV_KEY=False, THEME_DEV_KEY_FILE=str(self.tmp / 'dev-key')), \
                self.assertRaises(CommandError):
            run('dev', 'eggs', '--once')
