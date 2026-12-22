"""Tenant admin access tests. All data is obviously fake (ACME-TEST, example.test).

The Tenant table lives in the public schema, which stays on the search path for store
requests, and /admin/ is served on every store domain. The Tenant admin must therefore only
work on the public schema: a store superuser must never see or edit other stores' rows.
"""
from django.contrib import admin
from django.contrib.auth import get_user_model
from django.db import connection
from django.test import RequestFactory
from django.urls import reverse
from django_tenants.test.client import TenantClient

from apps.dashboard.banners.tests.utils import TenantTestCase
from multitenancy.models import Tenant


class StoreTenantTestCase(TenantTestCase):
    """A store tenant named ACME-TEST, local storages, and a logged-in store superuser."""

    def setUp(self):
        super().setUp()
        self.superuser = get_user_model().objects.create_superuser(
            username='acme-test-root', email='acme-test-root@example.test', password=None)
        self.client = TenantClient(self.tenant)
        self.client.force_login(self.superuser)


class StoreDomainTenantAdminTests(StoreTenantTestCase):
    """A store superuser on the store's own domain gets nothing from the Tenant admin."""

    def test_changelist_is_refused(self):
        response = self.client.get(reverse('admin:multitenancy_tenant_changelist'))
        self.assertEqual(response.status_code, 403)
        self.assertNotContains(response, 'ACME-TEST', status_code=403)

    def test_change_view_is_refused(self):
        url = reverse('admin:multitenancy_tenant_change', args=[self.tenant.pk])
        self.assertEqual(self.client.get(url).status_code, 403)

    def test_change_post_does_not_edit_the_row(self):
        url = reverse('admin:multitenancy_tenant_change', args=[self.tenant.pk])
        response = self.client.post(url, {
            'name': 'ACME-TEST-RENAMED', 'paid_until': '2099-01-01', 'on_trial': 'on',
            's3_bucket_name': 'acme-test-bucket', 'schema_name': self.tenant.schema_name,
        })
        self.tenant.refresh_from_db()
        self.assertEqual(self.tenant.name, 'ACME-TEST')
        self.assertEqual(response.status_code, 403)

    def test_add_and_delete_views_are_refused(self):
        add = reverse('admin:multitenancy_tenant_add')
        delete = reverse('admin:multitenancy_tenant_delete', args=[self.tenant.pk])
        self.assertEqual(self.client.get(add).status_code, 403)
        self.assertEqual(self.client.get(delete).status_code, 403)
        self.assertEqual(self.client.post(delete, {'post': 'yes'}).status_code, 403)
        self.assertTrue(Tenant.objects.filter(pk=self.tenant.pk).exists())

    def test_multitenancy_app_is_hidden_from_admin_index(self):
        response = self.client.get(reverse('admin:index'))
        self.assertEqual(response.status_code, 200)
        self.assertNotIn('multitenancy', [app['app_label'] for app in response.context['app_list']])
        self.assertEqual(self.client.get(reverse('admin:app_list', args=['multitenancy'])).status_code, 404)


class TenantAdminPermissionTests(StoreTenantTestCase):
    """The permission checks themselves: deny everywhere except the public schema."""

    def setUp(self):
        super().setUp()
        self.model_admin = admin.site._registry[Tenant]
        self.request = RequestFactory().get('/admin/')
        self.request.user = self.superuser

    def permissions(self):
        ma, request = self.model_admin, self.request
        return {
            'module': ma.has_module_permission(request),
            'view': ma.has_view_permission(request),
            'view_obj': ma.has_view_permission(request, self.tenant),
            'add': ma.has_add_permission(request),
            'change': ma.has_change_permission(request),
            'change_obj': ma.has_change_permission(request, self.tenant),
            'delete': ma.has_delete_permission(request),
            'delete_obj': ma.has_delete_permission(request, self.tenant),
        }

    def test_all_denied_on_a_store_schema(self):
        self.assertEqual(connection.schema_name, self.tenant.schema_name)
        for name, allowed in self.permissions().items():
            with self.subTest(permission=name):
                self.assertFalse(allowed)

    def test_all_allowed_for_a_superuser_on_the_public_schema(self):
        connection.set_schema_to_public()
        try:
            for name, allowed in self.permissions().items():
                with self.subTest(permission=name):
                    self.assertTrue(allowed)
        finally:
            connection.set_tenant(self.tenant)

    def test_public_schema_still_requires_django_permissions(self):
        # An inactive superuser is refused by Django's own checks (and needs no auth tables,
        # which the public schema does not have).
        self.superuser.is_active = False
        connection.set_schema_to_public()
        try:
            for name, allowed in self.permissions().items():
                with self.subTest(permission=name):
                    self.assertFalse(allowed)
        finally:
            connection.set_tenant(self.tenant)


class DomainSiteTests(TenantTestCase):
    """#70: every store domain has a django.contrib.sites row, or Oscar cannot place orders."""

    def setUp(self):
        super().setUp()
        from django.contrib.sites.models import Site
        self.Site = Site

    def test_new_domain_gets_a_site(self):
        from multitenancy.models import Domain
        self.Site.objects.filter(domain='acme-test-new.example.test').delete()
        Domain.objects.create(domain='acme-test-new.example.test', tenant=self.tenant, is_primary=False)
        site = self.Site.objects.get(domain='acme-test-new.example.test')
        self.assertEqual(site.name, 'acme-test-new.example.test')

    def test_existing_site_is_never_changed(self):
        from multitenancy.models import Domain
        self.Site.objects.update_or_create(domain='acme-test-kept.example.test', defaults={'name': 'ACME-TEST kept'})
        domain = Domain.objects.create(domain='acme-test-kept.example.test', tenant=self.tenant, is_primary=False)
        domain.save()
        self.assertEqual(self.Site.objects.get(domain='acme-test-kept.example.test').name, 'ACME-TEST kept')

    def test_renamed_domain_gets_a_site_and_old_one_is_kept(self):
        from multitenancy.models import Domain
        domain = Domain.objects.create(domain='acme-test-old.example.test', tenant=self.tenant, is_primary=False)
        domain.domain = 'acme-test-renamed.example.test'
        domain.save()
        self.assertTrue(self.Site.objects.filter(domain='acme-test-renamed.example.test').exists())
        self.assertTrue(self.Site.objects.filter(domain='acme-test-old.example.test').exists())

    def test_long_domain_name_is_truncated_for_the_site_name(self):
        from multitenancy.sites import ensure_site
        domain = 'acme-test-' + 'x' * 60 + '.example.test'
        site, created = ensure_site(domain)
        self.assertTrue(created)
        self.assertEqual(site.domain, domain)
        self.assertLessEqual(len(site.name), 50)

    def test_backfill_command(self):
        from io import StringIO

        from django.core.management import call_command
        from multitenancy.models import Domain
        Domain.objects.create(domain='acme-test-backfill.example.test', tenant=self.tenant, is_primary=False)
        self.Site.objects.filter(domain='acme-test-backfill.example.test').delete()

        out = StringIO()
        call_command('ensure_domain_sites', '--dry-run', stdout=out)
        self.assertIn('acme-test-backfill.example.test', out.getvalue())
        self.assertFalse(self.Site.objects.filter(domain='acme-test-backfill.example.test').exists())

        out = StringIO()
        call_command('ensure_domain_sites', stdout=out)
        self.assertTrue(self.Site.objects.filter(domain='acme-test-backfill.example.test').exists())
        out = StringIO()
        call_command('ensure_domain_sites', stdout=out)
        self.assertIn('0 created', out.getvalue())
