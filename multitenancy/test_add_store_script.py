"""The Django steps of deploy/ubuntu/add-store.sh, run exactly as the script runs them (its PY_* blocks, values from
the environment). All data is obviously fake (ACME-TEST, example.test)."""
import contextlib
import datetime
import io
import os
import re
from pathlib import Path
from unittest import mock

from django.conf import settings
from django_tenants.utils import get_tenant_domain_model, get_tenant_model, schema_context

from apps.dashboard.banners.tests.utils import TenantTestCase
from apps.subscriptions.models import TenantSubscription
from apps.themes import services as theme_services
from apps.themes.models import TenantThemePin
from apps.themes.resolver import newest_approved
from apps.themes.testing import install_platform_themes

SCRIPT = Path(settings.BASE_DIR) / 'deploy' / 'ubuntu' / 'add-store.sh'
SCHEMA = 'acme_test_addstore'
DOMAINS = 'acme-test-addstore.example.test www.acme-test-addstore.example.test'


def script_block(name):
    """The Python code of a PY_<name>='...' assignment in add-store.sh."""
    match = re.search(r"^%s='\n(.*?)\n'$" % re.escape(name), SCRIPT.read_text(), re.S | re.M)
    assert match, f'{name} not found in {SCRIPT}'
    return match.group(1)


def drop_store():
    with schema_context('public'):
        tenant = get_tenant_model().objects.filter(schema_name=SCHEMA).first()
        if tenant:
            TenantThemePin.objects.filter(tenant=tenant).delete()
            tenant.delete(force_drop=True)


class AddStoreScriptTests(TenantTestCase):
    @classmethod
    def setUpClass(cls):
        super().setUpClass()
        cls.addClassCleanup(drop_store)  # registered before creation: dropped even if setup fails midway
        install_platform_themes()  # idempotent: restores the run's themes if another class cleaned the registry
        # legacy (seeded) allows unlimited custom domains, so the www domain passes the Domain guard.
        cls.first_create = cls.run_block('PY_CREATE', STORE_PLAN='legacy')
        cls.first_theme = cls.run_block('PY_THEME')

    @staticmethod
    def env(**overrides):
        values = {'STORE_SCHEMA': SCHEMA, 'STORE_NAME': 'ACME-TEST Add Store', 'STORE_DOMAINS': DOMAINS,
                  'STORE_THEME': 'eggs', 'STORE_PLAN': '', 'STORE_PAID_UNTIL': '2099-01-01', 'STORE_TRIAL': '1',
                  'STORE_OWNER_EMAIL': ''}
        values.update(overrides)
        return values

    @classmethod
    def run_block(cls, name, **overrides):
        """Run one block as `primzel-manage shell -c` would: on the public schema. Returns (exit code, output)."""
        out = io.StringIO()
        code = 0
        with schema_context('public'), mock.patch.dict(os.environ, cls.env(**overrides)), \
                contextlib.redirect_stdout(out):
            try:
                exec(script_block(name), {'__name__': '__main__'})
            except SystemExit as exit_:
                code = exit_.code if isinstance(exit_.code, int) else 1
        return code, out.getvalue()

    def test_blocks_take_no_values_from_the_shell(self):
        # The blocks sit in single quotes: bash substitutes nothing into them, every value comes from os.environ.
        for name in ('PY_CHECK', 'PY_CREATE', 'PY_THEME', 'PY_OWNER_EXISTS'):
            self.assertNotIn("'", script_block(name), name)

    def test_creates_the_store_with_its_domains(self):
        self.assertEqual(self.first_create[0], 0, self.first_create[1])
        with schema_context('public'):
            tenant = get_tenant_model().objects.get(schema_name=SCHEMA)
            domains = get_tenant_domain_model().objects.filter(tenant=tenant)
            self.assertEqual(tenant.name, 'ACME-TEST Add Store')
            self.assertEqual(tenant.paid_until, datetime.date(2099, 1, 1))
            self.assertTrue(tenant.on_trial)
            self.assertEqual(sorted(d.domain for d in domains), sorted(DOMAINS.split()))
            self.assertEqual([d.domain for d in domains if d.is_primary], ['acme-test-addstore.example.test'])

    def test_pins_the_newest_approved_theme_and_assigns_the_plan(self):
        self.assertEqual(self.first_theme[0], 0, self.first_theme[1])
        with schema_context('public'):
            tenant = get_tenant_model().objects.get(schema_name=SCHEMA)
            self.assertEqual(theme_services.current_pin(tenant).version, newest_approved('eggs'))
            self.assertEqual(TenantSubscription.objects.get(tenant=tenant).tier.slug, 'legacy')

    def test_rerun_keeps_what_exists(self):
        with schema_context('public'):
            tenant = get_tenant_model().objects.get(schema_name=SCHEMA)
            pin_before = theme_services.current_pin(tenant).version_id
        code, output = self.run_block('PY_CREATE', STORE_NAME='ACME-TEST Renamed', STORE_TRIAL='0', STORE_PLAN='legacy')
        self.assertEqual(code, 0, output)
        self.assertIn('already exists', output)
        self.assertIn('Plan: already on legacy', output)
        code, output = self.run_block('PY_THEME', STORE_THEME='classic')
        self.assertEqual(code, 0, output)
        self.assertIn('left as it is', output)
        with schema_context('public'):
            tenant.refresh_from_db()
            self.assertEqual(tenant.name, 'ACME-TEST Add Store')
            self.assertTrue(tenant.on_trial)
            self.assertEqual(theme_services.current_pin(tenant).version_id, pin_before)
            self.assertEqual(get_tenant_domain_model().objects.filter(tenant=tenant).count(), 2)

    def test_rerun_adds_a_new_domain(self):
        self.addCleanup(lambda: get_tenant_domain_model().objects.filter(
            domain='acme-test-addstore-2.example.test').delete())
        code, output = self.run_block('PY_CREATE', STORE_DOMAINS=DOMAINS + ' acme-test-addstore-2.example.test')
        self.assertEqual(code, 0, output)
        self.assertIn('Added domain acme-test-addstore-2.example.test', output)
        with schema_context('public'):
            added = get_tenant_domain_model().objects.get(domain='acme-test-addstore-2.example.test')
            self.assertEqual(added.tenant.schema_name, SCHEMA)
            self.assertFalse(added.is_primary)

    def test_check_passes_for_a_new_store(self):
        code, output = self.run_block('PY_CHECK', STORE_SCHEMA='acme_test_addstore_new',
                                      STORE_DOMAINS='acme-test-new.example.test', STORE_PLAN='legacy')
        self.assertEqual(code, 0, output)
        self.assertIn('STORE new', output)
        self.assertIn('THEME eggs ' + newest_approved('eggs').version, output)

    def test_check_refuses_a_domain_of_another_store(self):
        other = get_tenant_domain_model().objects.filter(tenant=self.tenant).first()
        code, output = self.run_block('PY_CHECK', STORE_DOMAINS=other.domain.upper())
        self.assertEqual(code, 1)
        self.assertIn(f'ERROR {other.domain.upper()} is already a domain of schema {self.tenant.schema_name}.', output)

    def test_check_refuses_unknown_theme_plan_and_the_public_schema(self):
        code, output = self.run_block('PY_CHECK', STORE_SCHEMA='public', STORE_DOMAINS='acme-test-x.example.test',
                                      STORE_THEME='acme-test-missing', STORE_PLAN='acme-test-missing')
        self.assertEqual(code, 1)
        self.assertIn('ERROR the public schema is the platform', output)
        self.assertIn('ERROR theme acme-test-missing has no approved platform version', output)
        self.assertIn('ERROR plan acme-test-missing does not exist', output)

    def test_create_refuses_a_domain_taken_since_the_check(self):
        other = get_tenant_domain_model().objects.filter(tenant=self.tenant).first()
        code, output = self.run_block('PY_CREATE', STORE_DOMAINS=other.domain)
        self.assertEqual(code, 1)
        with schema_context('public'):
            self.assertEqual(get_tenant_domain_model().objects.get(domain=other.domain).tenant, self.tenant)

    def test_owner_check_finds_users_by_login_or_email(self):
        from django.contrib.auth import get_user_model
        with schema_context(SCHEMA):
            self.assertIn('no', self.run_owner_check('acme-test-owner@example.test'))
            get_user_model().objects.create_user(username='acme-test-owner', email='acme-test-owner@example.test')
            self.assertIn('yes', self.run_owner_check('ACME-TEST-OWNER@example.test'.lower()))

    def run_owner_check(self, email):
        out = io.StringIO()
        with mock.patch.dict(os.environ, self.env(STORE_OWNER_EMAIL=email)), contextlib.redirect_stdout(out):
            exec(script_block('PY_OWNER_EXISTS'), {'__name__': '__main__'})
        return out.getvalue()


    def test_check_refuses_more_custom_domains_than_the_plan_allows(self):
        # A new store without --plan gets the fallback plan, which allows no custom domains (seeded).
        code, output = self.run_block('PY_CHECK', STORE_SCHEMA='acme_test_addstore_new',
                                      STORE_DOMAINS='acme-test-new.example.test www.acme-test-new.example.test')
        self.assertEqual(code, 1, output)
        self.assertIn('allows 0 custom domain(s) besides the primary one; this would make 1.', output)
        code, output = self.run_block('PY_CHECK', STORE_SCHEMA='acme_test_addstore_new', STORE_PLAN='legacy',
                                      STORE_DOMAINS='acme-test-new.example.test www.acme-test-new.example.test')
        self.assertEqual(code, 0, output)

    def test_create_reports_the_domain_guard_instead_of_going_around_it(self):
        from apps.subscriptions.resolver import invalidate_tenant
        with schema_context('public'):
            TenantSubscription.objects.filter(tenant=self.tenant).delete()  # rolled back after the test
            invalidate_tenant(self.tenant)
            self.addCleanup(invalidate_tenant, self.tenant)
            primary = get_tenant_domain_model().objects.filter(tenant=self.tenant).first().domain
        code, output = self.run_block('PY_CREATE', STORE_SCHEMA=self.tenant.schema_name,
                                      STORE_DOMAINS=primary + ' acme-test-guard.example.test')
        self.assertEqual(code, 1)
        with schema_context('public'):
            self.assertFalse(get_tenant_domain_model().objects.filter(domain='acme-test-guard.example.test').exists())
