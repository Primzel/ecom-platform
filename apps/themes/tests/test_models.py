from django.db import IntegrityError, connection, transaction
from django_tenants.utils import get_public_schema_name

from apps.dashboard.configurable_menu.tests.utils import TenantTestCase
from apps.themes.models import TenantThemeAllowance, TenantThemePin, Theme, ThemeVersion


def make_version(name='acme-test-theme', version='1.0.0', status=ThemeVersion.STATUS_APPROVED):
    theme, _ = Theme.objects.get_or_create(name=name, defaults={'display_name': 'ACME-TEST', 'tier': 'platform'})
    return ThemeVersion.objects.create(theme=theme, version=version, manifest={}, sha256='0' * 64,
                                       key_id='acme-test-key-1', status=status)


class ModelTests(TenantTestCase):
    def test_theme_version_is_unique(self):
        make_version()
        with self.assertRaises(IntegrityError), transaction.atomic():
            make_version()

    def test_one_pin_per_tenant(self):
        v1 = make_version(version='1.0.0')
        v2 = make_version(version='1.1.0')
        TenantThemePin.objects.create(tenant=self.tenant, version=v1)
        with self.assertRaises(IntegrityError), transaction.atomic():
            TenantThemePin.objects.create(tenant=self.tenant, version=v2)

    def test_allowance_is_unique(self):
        theme = make_version().theme
        TenantThemeAllowance.objects.create(tenant=self.tenant, theme=theme)
        with self.assertRaises(IntegrityError), transaction.atomic():
            TenantThemeAllowance.objects.create(tenant=self.tenant, theme=theme)

    def test_tables_live_in_public_schema_only(self):
        with connection.cursor() as cursor:
            cursor.execute("SELECT table_schema FROM information_schema.tables WHERE table_name = 'themes_themeversion'")
            schemas = {row[0] for row in cursor.fetchall()}
        self.assertIn(get_public_schema_name(), schemas)
        self.assertNotIn(self.tenant.schema_name, schemas)
