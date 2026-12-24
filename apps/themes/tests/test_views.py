from django.contrib.auth import get_user_model
from django.contrib.auth.models import AnonymousUser
from django.http import Http404
from django.test import RequestFactory, override_settings
from django.urls import reverse
from django_tenants.test.client import TenantClient
from django_tenants.utils import schema_context

from apps.catalogue.tests.utils import TenantTestCase as EggsTenantTestCase
from apps.dashboard.configurable_menu.tests.utils import TenantTestCase
from apps.themes import admin as themes_admin
from apps.themes import services
from apps.themes.models import TenantThemePin, ThemeVersion
from apps.themes.resolver import newest_approved
from apps.themes.testing import ThemeTestMixin, platform_superuser
from apps.themes.tests.helpers import FIXTURE_THEME, copy_fixture_theme
from apps.themes.views import dev_asset

STORAGES = {
    'default': {'BACKEND': 'django.core.files.storage.FileSystemStorage'},
    'staticfiles': {'BACKEND': 'django.contrib.staticfiles.storage.StaticFilesStorage'},
}


def make_user(username, **flags):
    return get_user_model().objects.create(username=username, email=f'{username}@example.test', **flags)


def use_plain_storages(test):
    # Class-level override_settings is ignored on TenantTestCase (its setUpClass skips super()): apply per test.
    storages = override_settings(STORAGES=STORAGES)
    storages.enable()
    test.addCleanup(storages.disable)


class ChooserViewTests(ThemeTestMixin, TenantTestCase):
    @classmethod
    def setUpClass(cls):
        super().setUpClass()
        cls.v1 = cls.install_theme(FIXTURE_THEME, tenant=cls.tenant)
        cls.v2 = cls.install_theme(FIXTURE_THEME, version='1.1.0', tenant=cls.tenant)
        cls.other = cls.install_theme(copy_fixture_theme('acme-test-other'))  # not allowed for this store

    def setUp(self):
        use_plain_storages(self)
        self.client = TenantClient(self.tenant)
        self.url = reverse('dashboard:themes:chooser')
        self.staff = make_user('acme-test-staff', is_staff=True)

    def post(self, **data):
        return self.client.post(self.url, data)

    def test_anonymous_and_customers_are_denied(self):
        self.assertIn(self.client.get(self.url).status_code, (302, 403))
        self.client.force_login(make_user('acme-test-customer'))
        self.assertEqual(self.client.get(self.url).status_code, 403)
        self.assertEqual(self.post(action='apply', version_id=self.v1.pk).status_code, 403)
        self.assertFalse(TenantThemePin.objects.exists())

    def test_lists_only_this_stores_themes(self):
        self.client.force_login(self.staff)
        response = self.client.get(self.url)
        self.assertEqual(response.status_code, 200)
        listed = {v.pk for v in response.context['versions']}
        self.assertEqual(listed, {self.v1.pk, self.v2.pk})

    def test_apply_and_rollback(self):
        self.client.force_login(self.staff)
        self.assertEqual(self.post(action='apply', version_id=self.v1.pk, lock_version='').status_code, 302)
        self.assertEqual(self.post(action='apply', version_id=self.v2.pk, lock_version='1').status_code, 302)
        self.assertEqual(TenantThemePin.objects.get().version_id, self.v2.pk)
        # The rollback button names the theme as well as the version it returns to.
        self.assertContains(self.client.get(self.url),
                            f'Go back to {self.v1.theme.display_name} {self.v1.version}')
        self.assertEqual(self.post(action='rollback', lock_version='2').status_code, 302)
        self.assertEqual(TenantThemePin.objects.get().version_id, self.v1.pk)

    def test_not_allowed_is_403_and_stale_is_409(self):
        self.client.force_login(self.staff)
        self.assertEqual(self.post(action='apply', version_id=self.other.pk, lock_version='').status_code, 403)
        self.post(action='apply', version_id=self.v1.pk, lock_version='')
        self.assertEqual(self.post(action='apply', version_id=self.v2.pk, lock_version='').status_code, 409)
        self.assertEqual(self.post(action='apply', version_id='abc').status_code, 400)

    def test_preview_and_exit(self):
        self.client.force_login(self.staff)
        self.assertEqual(self.post(action='preview', version_id=self.v2.pk).status_code, 302)
        self.assertEqual(self.client.session[services.PREVIEW_SESSION_KEY], self.v2.pk)
        self.post(action='exit_preview')
        self.assertNotIn(services.PREVIEW_SESSION_KEY, self.client.session)


class PreviewBannerTests(EggsTenantTestCase):
    """Uses the run's real eggs package (installed by the test runner)."""

    def setUp(self):
        use_plain_storages(self)
        self.eggs = newest_approved('eggs')
        with schema_context('public'):
            services.allow(self.tenant, self.eggs.theme, user=platform_superuser())
        self.client = TenantClient(self.tenant)

    def test_banner_only_for_the_previewing_staff_user(self):
        self.assertNotIn('theme-preview-banner', self.client.get(reverse('catalogue:index')).content.decode())
        self.client.force_login(make_user('acme-test-staff', is_staff=True))
        self.client.post(reverse('dashboard:themes:chooser'), {'action': 'preview', 'version_id': self.eggs.pk})
        html = self.client.get(reverse('catalogue:index')).content.decode()
        self.assertIn('theme-preview-banner', html)
        self.assertIn(f'Previewing eggs {self.eggs.version}', html)
        other = TenantClient(self.tenant)
        self.assertNotIn('theme-preview-banner', other.get(reverse('catalogue:index')).content.decode())


class DevAssetTests(ThemeTestMixin, TenantTestCase):
    @classmethod
    def setUpClass(cls):
        super().setUpClass()
        cls.version = cls.install_theme(FIXTURE_THEME)

    def request(self):
        return RequestFactory().get('/theme-assets/x')

    def test_serves_installed_versions(self):
        with override_settings(THEME_SERVE_ASSETS=True):
            response = dev_asset(self.request(), 'acme-test-theme', '1.0.0', 'css/acme-test.css')
            self.assertEqual(response.status_code, 200)
            self.assertIn(b'#123456', b''.join(response.streaming_content))

    def test_refuses(self):
        with override_settings(THEME_SERVE_ASSETS=True):
            for name, version, path in (('acme-test-theme', '1.0.0', '../theme.json'),
                                        ('acme-test-theme', '1.0.0', 'css/missing.css'),
                                        ('acme-test-theme', '9.9.9', 'css/acme-test.css'),
                                        ('../x', '1.0.0', 'css/acme-test.css')):
                with self.subTest(path=path, version=version, name=name), self.assertRaises(Http404):
                    dev_asset(self.request(), name, version, path)
        with override_settings(THEME_SERVE_ASSETS=False), self.assertRaises(Http404):
            dev_asset(self.request(), 'acme-test-theme', '1.0.0', 'css/acme-test.css')

    def test_revoked_versions_are_not_served(self):
        with schema_context('public'):
            ThemeVersion.objects.filter(pk=self.version.pk).update(status=ThemeVersion.STATUS_REVOKED)
        with override_settings(THEME_SERVE_ASSETS=True), self.assertRaises(Http404):
            dev_asset(self.request(), 'acme-test-theme', '1.0.0', 'css/acme-test.css')


class AdminAccessTests(TenantTestCase):
    def setUp(self):
        hosts = override_settings(PLATFORM_ADMIN_HOSTS=['platform.example.test'],
                                  ALLOWED_HOSTS=['platform.example.test', 'shop.example.test'])
        hosts.enable()
        self.addCleanup(hosts.disable)

    def request(self, user, host='platform.example.test'):
        request = RequestFactory().get('/admin/', HTTP_HOST=host)
        request.user = user
        return request

    def test_only_public_schema_superusers_on_the_platform_host(self):
        superuser = platform_superuser()
        staff = make_user('acme-test-staff', is_staff=True)
        with schema_context('public'):
            self.assertTrue(themes_admin.can_manage(self.request(superuser)))
            self.assertFalse(themes_admin.can_manage(self.request(staff)))
            self.assertFalse(themes_admin.can_manage(self.request(AnonymousUser())))
            self.assertFalse(themes_admin.can_manage(self.request(superuser, host='shop.example.test')))
        # A store's own admin site never sees the registry.
        self.assertFalse(themes_admin.can_manage(self.request(superuser)))
