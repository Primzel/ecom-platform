"""Test support for anything that renders themed templates. All names and keys are obviously fake (ACME-TEST).

ThemeTestMixin gives each test class its own temporary theme store, local cache and test signing keys, all trusted
only inside the test (override_settings). Signature checks stay on: test packages are signed with test keys.
"""
import os
import tempfile
from types import SimpleNamespace

from django.db import DEFAULT_DB_ALIAS
from django.db.backends.base.creation import TEST_DATABASE_PREFIX
from django.test import override_settings
from django.test.runner import DiscoverRunner
from django_tenants.utils import schema_context

from apps.themes.package import build_package, digest
from apps.themes.signing import generate_keypair, sign
from apps.themes.store import get_store

PLATFORM_KEY_ID = 'acme-test-key-platform'
PARTNER_KEY_ID = 'acme-test-key-partner'
STORE_KEY_ID = 'acme-test-key-store'


def platform_superuser():
    """Stands in for a public-schema superuser: the services check flags and read the id only."""
    return SimpleNamespace(pk=990001, is_authenticated=True, is_active=True, is_superuser=True, is_staff=True)


class ThemeTestMixin:
    @classmethod
    def setUpClass(cls):
        cls._theme_keys = {}
        trusted = {}
        for key_id, tier in ((PLATFORM_KEY_ID, 'platform'), (PARTNER_KEY_ID, 'partner'), (STORE_KEY_ID, 'store')):
            private, public = generate_keypair()
            cls._theme_keys[key_id] = private
            trusted[key_id] = {'public_key': public, 'tier': tier}
        # The store key's private PEM goes to a 0600 file (mkstemp), as the secrets store would mount it.
        descriptor, cls._store_key_file = tempfile.mkstemp(prefix='acme-test-store-key-')
        with os.fdopen(descriptor, 'wb') as handle:
            handle.write(cls._theme_keys[STORE_KEY_ID])
        cls._theme_settings = override_settings(
            THEME_STORE='file://' + tempfile.mkdtemp(prefix='acme-test-store-'),
            THEME_CACHE_DIR=tempfile.mkdtemp(prefix='acme-test-cache-'),
            THEME_ASSET_TARGET='cache',
            THEME_ASSET_URL='/theme-assets/',
            THEME_TRUSTED_KEYS=trusted,
            THEME_TRUST_DEV_KEY=False,
            THEME_STORE_SIGNING_KEY_ID=STORE_KEY_ID,
            THEME_STORE_SIGNING_KEY_FILE=cls._store_key_file,
        )
        cls._theme_settings.enable()
        try:
            super().setUpClass()
        except BaseException:
            cls._theme_settings.disable()
            os.unlink(cls._store_key_file)
            raise

    @classmethod
    def tearDownClass(cls):
        # TenantTestCase.setUpClass opens no class-level transaction, so rows made there outlive the class.
        from apps.themes.models import TenantThemeAllowance, TenantThemePin, Theme, ThemeUploadJob, ThemeVersion
        with schema_context('public'):
            TenantThemePin.objects.all().delete()
            TenantThemeAllowance.objects.all().delete()
            # FK order: jobs and pins point at versions/themes, versions at themes. Store-tier rows are test-made.
            ThemeUploadJob.objects.all().delete()
            ThemeVersion.objects.filter(theme__name__startswith='acme-test').delete()
            ThemeVersion.objects.filter(theme__tier='store').delete()
            Theme.objects.filter(name__startswith='acme-test').delete()
            Theme.objects.filter(tier='store').delete()
        super().tearDownClass()
        cls._theme_settings.disable()
        try:
            os.unlink(cls._store_key_file)
        except OSError:
            pass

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


# --- the whole test run -------------------------------------------------------------------------------------------

def themes_source_dir():
    from django.conf import settings
    from pathlib import Path
    return Path(settings.BASE_DIR) / 'themes'


def install_platform_themes():
    """Publish every theme in themes/ (signed with this run's test key) and install and approve it. Idempotent:
    a test class that cleaned the registry gets the themes back from the already-filled store and cache."""
    from django.conf import settings
    from apps.themes import services
    from apps.themes.models import ThemeVersion
    key_id, private = settings.THEME_TEST_SIGNING_KEY
    admin = platform_superuser()
    store = get_store()
    with schema_context('public'):
        for source in sorted(p for p in themes_source_dir().iterdir() if (p / 'theme.json').is_file()):
            manifest, package = build_package(source)
            if not store.exists(manifest.name, manifest.version):
                store.put(manifest.name, manifest.version, package, sign(private, key_id, digest(package)))
            version = ThemeVersion.objects.filter(theme__name=manifest.name, version=manifest.version).first()
            if version is None:
                version = services.install(manifest.name, manifest.version, user=admin)
            if not version.is_approved:
                services.approve(version, user=admin)


class ThemeAwareTestRunner(DiscoverRunner):
    """Gives the whole run a temporary theme store and cache, trusts a test key made for this run only, and installs
    the real themes, so storefront tests render eggs exactly as production does: from a verified package."""

    def setup_test_environment(self, **kwargs):
        super().setup_test_environment(**kwargs)
        from django.conf import settings
        private, public = generate_keypair()
        settings.THEME_STORE = 'file://' + tempfile.mkdtemp(prefix='acme-test-run-store-')
        settings.THEME_CACHE_DIR = tempfile.mkdtemp(prefix='acme-test-run-cache-')
        settings.THEME_ASSET_TARGET = 'cache'
        settings.THEME_ASSET_URL = '/theme-assets/'
        settings.THEME_TRUSTED_KEYS = {'acme-test-key-run': {'public_key': public, 'tier': 'platform'}}
        settings.THEME_TEST_SIGNING_KEY = ('acme-test-key-run', private)
        settings.THEME_TRUST_DEV_KEY = False
        self._celery_environment = isolate_celery()

    def teardown_test_environment(self, **kwargs):
        restore_celery(self._celery_environment)
        super().teardown_test_environment(**kwargs)

    def setup_databases(self, **kwargs):
        config = super().setup_databases(**kwargs)
        # Only into a test database this run set up: with no database created (a label of SimpleTestCases only, or a
        # test module that failed to import) the default connection still points at the developer's real database.
        if created_test_database(config):
            install_platform_themes()
        return config


TEST_BROKER_URL = 'memory://'
TEST_RESULT_BACKEND = 'cache+memory://'


def isolate_celery():
    """Keep tasks queued by tests (on_commit receivers calling .delay()) inside the test process. Without this they
    reach the developer's real Redis, and a running worker executes them against the real database, not the test
    one. The in-memory broker holds them; nothing consumes them, as in CI where no worker runs.

    Celery reads CELERY_BROKER_URL and CELERY_RESULT_BACKEND from the environment before its own config, so both are
    overridden for this process. Returns the previous environment values for restore_celery."""
    from e_store_primzel.settings.celery import celery_app
    previous = {name: os.environ.get(name) for name in ('CELERY_BROKER_URL', 'CELERY_RESULT_BACKEND')}
    os.environ['CELERY_BROKER_URL'] = TEST_BROKER_URL
    os.environ['CELERY_RESULT_BACKEND'] = TEST_RESULT_BACKEND
    celery_app.conf.broker_url = TEST_BROKER_URL
    celery_app.conf.result_backend = TEST_RESULT_BACKEND
    return previous


def restore_celery(previous):
    for name, value in previous.items():
        if value is None:
            os.environ.pop(name, None)
        else:
            os.environ[name] = value


def created_test_database(old_config, alias=DEFAULT_DB_ALIAS):
    """True if Django's setup_databases (its return value, old_config) set up a test database for `alias` whose
    NAME is a test database name: the `test_` prefix, or the TEST NAME configured for that database."""
    for connection, _old_name, _destroy in old_config or ():
        if connection.alias != alias:
            continue
        name = connection.settings_dict.get('NAME') or ''
        configured = (connection.settings_dict.get('TEST') or {}).get('NAME')
        return name.startswith(TEST_DATABASE_PREFIX) or (bool(configured) and name == configured)
    return False
