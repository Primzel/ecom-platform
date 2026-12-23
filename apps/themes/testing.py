"""Test support for anything that renders themed templates. All names and keys are obviously fake (ACME-TEST).

ThemeTestMixin gives each test class its own temporary theme store, local cache and test signing keys, all trusted
only inside the test (override_settings). Signature checks stay on: test packages are signed with test keys.
"""
import tempfile
from types import SimpleNamespace

from django.test import override_settings
from django_tenants.utils import schema_context

from apps.themes.package import build_package, digest
from apps.themes.signing import generate_keypair, sign
from apps.themes.store import get_store

PLATFORM_KEY_ID = 'acme-test-key-platform'
PARTNER_KEY_ID = 'acme-test-key-partner'


def platform_superuser():
    """Stands in for a public-schema superuser: the services check flags and read the id only."""
    return SimpleNamespace(pk=990001, is_authenticated=True, is_active=True, is_superuser=True, is_staff=True)


class ThemeTestMixin:
    @classmethod
    def setUpClass(cls):
        cls._theme_keys = {}
        trusted = {}
        for key_id, tier in ((PLATFORM_KEY_ID, 'platform'), (PARTNER_KEY_ID, 'partner')):
            private, public = generate_keypair()
            cls._theme_keys[key_id] = private
            trusted[key_id] = {'public_key': public, 'tier': tier}
        cls._theme_settings = override_settings(
            THEME_STORE='file://' + tempfile.mkdtemp(prefix='acme-test-store-'),
            THEME_CACHE_DIR=tempfile.mkdtemp(prefix='acme-test-cache-'),
            THEME_ASSET_TARGET='cache',
            THEME_ASSET_URL='/theme-assets/',
            THEME_TRUSTED_KEYS=trusted,
        )
        cls._theme_settings.enable()
        super().setUpClass()

    @classmethod
    def tearDownClass(cls):
        # TenantTestCase.setUpClass opens no class-level transaction, so rows made there outlive the class.
        from apps.themes.models import TenantThemeAllowance, TenantThemePin, Theme, ThemeVersion
        with schema_context('public'):
            TenantThemePin.objects.all().delete()
            TenantThemeAllowance.objects.all().delete()
            ThemeVersion.objects.all().delete()
            Theme.objects.all().delete()
        super().tearDownClass()
        cls._theme_settings.disable()

    @classmethod
    def publish_theme(cls, source, version=None, key_id=PLATFORM_KEY_ID):
        """Build, sign and publish a theme source folder to the test store. Returns the Manifest."""
        manifest, package = build_package(source, version_override=version)
        store = get_store()
        if not store.exists(manifest.name, manifest.version):
            store.put(manifest.name, manifest.version, package,
                      sign(cls._theme_keys[key_id], key_id, digest(package)))
        return manifest

    @classmethod
    def install_theme(cls, source, version=None, tenant=None, approve=True, key_id=PLATFORM_KEY_ID):
        """Publish, install and (by default) approve a theme, and allow it for `tenant`. Returns the ThemeVersion."""
        from apps.themes import services
        from apps.themes.models import ThemeVersion
        manifest = cls.publish_theme(source, version, key_id)
        admin = platform_superuser()
        with schema_context('public'):
            theme_version = ThemeVersion.objects.filter(theme__name=manifest.name, version=manifest.version).first()
            if theme_version is None:
                theme_version = services.install(manifest.name, manifest.version, user=admin)
            if approve and not theme_version.is_approved:
                services.approve(theme_version, user=admin)
            if tenant is not None:
                services.allow(tenant, theme_version.theme, user=admin)
        return theme_version
