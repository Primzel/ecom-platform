import datetime
from types import SimpleNamespace

from django.conf import settings
from django.contrib.auth.models import AnonymousUser
from django.contrib.sessions.backends.signed_cookies import SessionStore
from django.db import connection
from django.template import Context, Template, TemplateDoesNotExist
from django.template.loader import get_template, render_to_string
from django_tenants.utils import schema_context

from apps.dashboard.configurable_menu.tests.utils import TenantTestCase
from apps.themes import services
from apps.themes.models import TenantThemeAllowance, TenantThemePin
from apps.themes.resolver import ActiveThemeMiddleware, active_theme, resolve
from apps.themes.testing import ThemeTestMixin
from apps.themes.tests.helpers import copy_fixture_theme
from multitenancy.models import Tenant


def staff_user(pk=1):
    return SimpleNamespace(pk=pk, is_authenticated=True, is_active=True, is_staff=True)


def themed_source(label, extra=None):
    """A copy of the fixture theme whose hello.html says `label`, plus any extra {path: text} templates."""
    source = copy_fixture_theme()
    (source / 'templates/acme_test/hello.html').write_text(f'{{% load i18n theme_tags %}}ACME-TEST {label}')
    for path, text in (extra or {}).items():
        target = source / 'templates' / path
        target.parent.mkdir(parents=True, exist_ok=True)
        target.write_text(text)
    return source


class LoaderTests(ThemeTestMixin, TenantTestCase):
    @classmethod
    def setUpClass(cls):
        super().setUpClass()
        cls.v1 = cls.install_theme(themed_source('one', {'registration/logged_out.html': 'ACME-TEST themed'}),
                                   version='1.0.0', tenant=cls.tenant)
        cls.v2 = cls.install_theme(themed_source('two'), version='1.1.0', tenant=cls.tenant)

    def setUp(self):
        self.staff = staff_user()

    def pin(self, version):
        current = TenantThemePin.objects.filter(tenant=self.tenant).first()
        services.pin(version, user=self.staff, lock_version=current.lock_version if current else None)

    def test_theme_wins_and_missing_templates_fall_through(self):
        self.pin(self.v1)
        self.assertEqual(render_to_string('registration/logged_out.html'), 'ACME-TEST themed')
        self.assertIn('django/contrib/admin', get_template('admin/base.html').origin.name)

    def test_pin_change_applies_on_next_render_without_restart(self):
        self.pin(self.v1)
        self.assertEqual(render_to_string('acme_test/hello.html'), 'ACME-TEST one')
        self.pin(self.v2)
        self.assertEqual(render_to_string('acme_test/hello.html'), 'ACME-TEST two')
        services.rollback(user=self.staff, lock_version=2)
        self.assertEqual(render_to_string('acme_test/hello.html'), 'ACME-TEST one')

    def test_stores_are_isolated(self):
        self.pin(self.v1)
        other = Tenant(schema_name='acme_test_other', name='ACME-TEST Other', paid_until=datetime.date(2099, 1, 1),
                       on_trial=False)
        other.auto_create_schema = False
        with schema_context('public'):
            other.save()
            TenantThemeAllowance.objects.create(tenant=other, theme=self.v2.theme)
            TenantThemePin.objects.create(tenant=other, version=self.v2)
        try:
            connection.set_tenant(other)
            self.assertEqual(render_to_string('acme_test/hello.html'), 'ACME-TEST two')
        finally:
            connection.set_tenant(self.tenant)
        self.assertEqual(render_to_string('acme_test/hello.html'), 'ACME-TEST one')

    def test_no_theme_on_public_schema(self):
        self.pin(self.v1)
        try:
            connection.set_schema_to_public()
            with self.assertRaises(TemplateDoesNotExist):
                get_template('acme_test/hello.html')
        finally:
            connection.set_tenant(self.tenant)

    def test_legacy_fallback_uses_newest_approved(self):
        self.tenant.template_dir_name = 'acme-test-theme'
        try:
            self.assertEqual(render_to_string('acme_test/hello.html'), 'ACME-TEST two')
        finally:
            self.tenant.template_dir_name = None

    def test_preview_only_for_staff(self):
        self.pin(self.v1)
        session = SessionStore()
        services.start_preview(SimpleNamespace(user=self.staff, session=session), self.v2)
        self.assertEqual(resolve(SimpleNamespace(user=self.staff, session=session)).pk, self.v2.pk)
        self.assertEqual(resolve(SimpleNamespace(user=AnonymousUser(), session=session)).pk, self.v1.pk)
        customer = SimpleNamespace(pk=2, is_authenticated=True, is_active=True, is_staff=False)
        self.assertEqual(resolve(SimpleNamespace(user=customer, session=session)).pk, self.v1.pk)

    def test_preview_of_a_disallowed_version_is_dropped(self):
        self.pin(self.v1)
        session = SessionStore()
        session['theme_preview'] = self.v2.pk
        TenantThemeAllowance.objects.filter(tenant=self.tenant).delete()
        self.assertEqual(resolve(SimpleNamespace(user=self.staff, session=session)).pk, self.v1.pk)
        self.assertNotIn('theme_preview', session)

    def test_middleware_sets_and_resets_the_active_theme(self):
        self.pin(self.v1)
        session = SessionStore()
        services.start_preview(SimpleNamespace(user=self.staff, session=session), self.v2)
        seen = []
        middleware = ActiveThemeMiddleware(lambda request: seen.append(active_theme()) or 'response')
        middleware(SimpleNamespace(user=self.staff, session=session))
        self.assertEqual(seen[0].pk, self.v2.pk)
        self.assertEqual(active_theme().pk, self.v1.pk)  # outside the request: the pin, never a preview

    def test_traversal_is_not_loaded(self):
        self.pin(self.v1)
        for name in ('../theme.json', '../../templates/acme_test/hello.html', '/etc/hosts'):
            with self.subTest(name), self.assertRaises(TemplateDoesNotExist):
                get_template(name)

    def test_theme_static(self):
        self.pin(self.v2)
        html = Template('{% load theme_tags %}{% theme_static "css/acme-test.css" %}').render(Context())
        self.assertEqual(html, '/theme-assets/acme-test-theme/1.1.0/css/acme-test.css')

    def test_theme_loader_is_never_wrapped_in_the_cached_loader(self):
        loaders = settings.TEMPLATES[0]['OPTIONS']['loaders']
        self.assertEqual(loaders[0], 'apps.themes.loader.ThemeTemplateLoader')
        self.assertNotIn('cached', repr(loaders))
