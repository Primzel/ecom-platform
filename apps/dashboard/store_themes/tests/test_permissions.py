from django.contrib.auth import get_user_model
from django.contrib.auth.models import Group, Permission
from django.db import connection
from django.test import SimpleTestCase
from django_tenants.utils import schema_context

from apps.dashboard.configurable_menu.tests.utils import TenantTestCase
from apps.dashboard.store_themes.models import StoreThemeAccess
from apps.subscriptions import registry, resolver
from apps.subscriptions.models import TenantSubscription, Tier
from apps.subscriptions.paths import feature_for_path

PERM_UPLOAD = 'store_themes.upload_store_theme'
PERM_PUBLISH = 'store_themes.publish_store_theme'
LIMIT_KEYS = ('themes.custom_themes_max', 'themes.custom_theme_versions_kept',
              'themes.custom_theme_max_bytes', 'themes.custom_theme_uploads_per_hour')


def make_user(username, **fields):
    user = get_user_model().objects.create_user(username=username, email=username + '@example.test', password=None)
    for name, value in fields.items():
        setattr(user, name, value)
    user.save()
    return user


class ConstantsTests(SimpleTestCase):
    def test_constants_match_permissions_and_registry(self):
        from apps.dashboard.store_themes import constants
        self.assertEqual(constants.PERM_UPLOAD, PERM_UPLOAD)
        self.assertEqual(constants.PERM_PUBLISH, PERM_PUBLISH)
        self.assertEqual(constants.FEATURE, 'themes.custom_themes')
        self.assertIsNotNone(registry.get(constants.FEATURE))


class RegistryTests(SimpleTestCase):
    def test_feature_is_off_by_default(self):
        definition = registry.get('themes.custom_themes')
        self.assertEqual(definition.kind, registry.FEATURE)
        self.assertFalse(definition.default)

    def test_limits_default_to_zero(self):
        for key in LIMIT_KEYS:
            with self.subTest(key=key):
                definition = registry.get(key)
                self.assertIsNotNone(definition)
                self.assertEqual(definition.kind, registry.LIMIT)
                self.assertEqual(definition.default, 0)


class PathTests(SimpleTestCase):
    def test_my_themes_is_gated_and_chooser_is_not(self):
        self.assertEqual(feature_for_path('/dashboard/theme/my/'), 'themes.custom_themes')
        self.assertEqual(feature_for_path('/dashboard/theme/my/3/preview/'), 'themes.custom_themes')
        self.assertIsNone(feature_for_path('/dashboard/theme/'))


class PermissionTests(TenantTestCase):
    def test_permissions_exist_in_store_schema(self):
        for codename in ('upload_store_theme', 'publish_store_theme'):
            with self.subTest(codename=codename):
                self.assertTrue(Permission.objects.filter(
                    codename=codename, content_type__app_label='store_themes').exists())

    def test_model_has_no_table_in_any_schema(self):
        # django.contrib.auth is a shared app, so its post_migrate hook also writes Permission rows into public
        # for every installed app (as it does for integrations). They are inert there: public has no store users,
        # and the unmanaged model never gets a table.
        table = StoreThemeAccess._meta.db_table
        for schema in (self.tenant.schema_name, 'public'):
            with self.subTest(schema=schema), schema_context(schema):
                self.assertNotIn(table, connection.introspection.table_names())

    def test_active_superuser_has_both(self):
        user = make_user('acme-test-super', is_staff=True, is_superuser=True)
        self.assertTrue(user.has_perm(PERM_UPLOAD))
        self.assertTrue(user.has_perm(PERM_PUBLISH))

    def test_plain_staff_has_neither_until_a_group_grants(self):
        user = make_user('acme-test-staff', is_staff=True)
        self.assertFalse(user.has_perm(PERM_UPLOAD))
        self.assertFalse(user.has_perm(PERM_PUBLISH))
        group = Group.objects.create(name='ACME-TEST themes')
        group.permissions.add(Permission.objects.get(codename='upload_store_theme',
                                                     content_type__app_label='store_themes'))
        user.groups.add(group)
        user = get_user_model().objects.get(pk=user.pk)
        self.assertTrue(user.has_perm(PERM_UPLOAD))
        self.assertFalse(user.has_perm(PERM_PUBLISH))

    def test_inactive_superuser_has_neither(self):
        user = make_user('acme-test-inactive', is_staff=True, is_superuser=True, is_active=False)
        self.assertFalse(user.has_perm(PERM_UPLOAD))


class DefaultEntitlementTests(TenantTestCase):
    def _on(self, slug):
        TenantSubscription.objects.filter(tenant=self.tenant).update(tier=Tier.objects.get(slug=slug))
        from django.core.cache import cache
        cache.clear()

    def test_legacy_tier_keeps_custom_themes_off_with_zero_limits(self):
        self._on('legacy')
        self.assertFalse(resolver.has_feature(self.tenant, 'themes.custom_themes'))
        for key in LIMIT_KEYS:
            with self.subTest(key=key):
                self.assertEqual(resolver.get_limit(self.tenant, key), 0)

    def test_free_tier_has_feature_off_and_zero_limits(self):
        self._on('free')
        self.assertFalse(resolver.has_feature(self.tenant, 'themes.custom_themes'))
        for key in LIMIT_KEYS:
            with self.subTest(key=key):
                self.assertEqual(resolver.get_limit(self.tenant, key), 0)
