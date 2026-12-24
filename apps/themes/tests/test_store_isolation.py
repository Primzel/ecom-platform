"""Store isolation: a code scan for unscoped store-theme queries, and two real stores rendering their own storefronts
(AC-3, AC-4, SC-4). All data is obviously fake (ACME-TEST).

The code scan parses the store-facing modules with `ast` and fails on any `Theme` / `ThemeVersion` /
`ThemeUploadJob` (or `StoreThemeReview`, a ThemeVersion proxy) manager chain that does not go through `.for_store(`:
`.objects`, `._default_manager` and `._base_manager`, however the model was imported (aliases, `models.Theme`) and
`getattr(Model, ...)`. Platform-only functions are exempt one chain at a time (function + model + manager method), each
with its reason; a new unscoped chain, or a known one moved to another function, fails, and so does an exemption that
no longer matches anything.

The render test builds a second real store schema (one extra migrate, like every TenantTestCase), so both stores
render their storefront through the real middleware, resolver and loader stack on one process.
"""
import ast
import datetime
from pathlib import Path

from django.conf import settings
from django.db import connection
from django.test import SimpleTestCase
from django.urls import reverse
from django_tenants.test.client import TenantClient
from django_tenants.utils import get_tenant_domain_model, schema_context

from apps.dashboard.store_themes.constants import PERM_PUBLISH, PERM_UPLOAD
from apps.themes import services, store_services
from apps.themes.models import TenantThemePin, Theme, ThemeUploadJob, ThemeVersion
from apps.themes.testing import platform_superuser
from apps.themes.tests import catalogue_theme as ct
from apps.themes.tests.test_store_services import StoreServiceTestCase, as_store, enable_store, fake_user
from apps.themes.tests.test_views import use_plain_storages
from multitenancy.models import Tenant

BASE = Path(settings.BASE_DIR)
SCANNED_DIRS = ('apps/dashboard/store_themes',)
SCANNED_FILES = ('apps/themes/store_services.py', 'apps/themes/tasks.py')
SKIPPED_PARTS = frozenset({'tests', 'migrations'})  # tests build cross-store rows on purpose; migrations hold no queries
SCOPED_MODELS = frozenset({'Theme', 'ThemeVersion', 'ThemeUploadJob', 'StoreThemeReview'})
MANAGERS = frozenset({'objects', '_default_manager', '_base_manager'})
SCOPE = 'for_store'

# (qualified function, model, first method after the manager) -> why it may skip for_store.
EXEMPTIONS = {
    ('apps.themes.store_services.start_upload', 'ThemeUploadJob', 'create'):
        'creates the job row with tenant_id taken from connection.tenant; no read',
    ('apps.themes.store_services._claim', 'ThemeUploadJob', 'select_for_update'):
        'Celery task body on the public schema: claims the job by its id; the tenant comes from the job row',
    ('apps.themes.store_services._commit', 'ThemeUploadJob', 'select_for_update'):
        'task body: re-locks the claimed job by id, then _check_job_tenant ties it to the tenant',
    ('apps.themes.store_services._commit', 'Theme', 'create'):
        'task body: creates the store theme with owner_tenant set to the job tenant; no read',
    ('apps.themes.store_services._commit', 'ThemeVersion', 'create'):
        'task body: creates a version of a theme read through for_store(tenant) just before; no read',
    ('apps.themes.store_services._fail', 'ThemeUploadJob', 'select_for_update'):
        'task body: marks the claimed job (by id) failed',
    ('apps.themes.store_services.review_queue', 'ThemeVersion', 'filter'):
        'platform reviewer only (public schema): the queue spans every store by design',
    ('apps.themes.store_services._locked_submitted', 'ThemeVersion', 'select_for_update'):
        'platform reviewer only (approve_store / reject, public schema): any store\'s submitted version',
    ('apps.themes.store_services._warm', 'ThemeVersion', 'select_related'):
        'on-commit hook of approve_store (platform): warms the cache for the version just approved',
    ('apps.themes.tasks._fail_exhausted', 'ThemeUploadJob', 'select_related'):
        'task body on the public schema: the job by id after the last retry',
    ('apps.themes.tasks._statuses_by_key', 'ThemeUploadJob', 'filter'):
        'daily quarantine cleanup on the public schema: iterates every store\'s quarantine keys',
    ('apps.themes.tasks._fail_stale_jobs', 'ThemeUploadJob', 'filter'):
        'daily quarantine cleanup on the public schema: stale jobs of every store',
}


# --- the scanner ------------------------------------------------------------------------------------------------

class _Finding:
    def __init__(self, module, function, model, method, line):
        self.module, self.function, self.model, self.method, self.line = module, function, model, method, line

    @property
    def key(self):
        return (self.function, self.model, self.method)

    def __str__(self):
        return f'{self.module}:{self.line} {self.function}: {self.model}.<manager>.{self.method or "?"} without .{SCOPE}('


def _model_aliases(tree):
    """Local names bound to a scoped model by `from ... import Model [as alias]`."""
    aliases = {name: name for name in SCOPED_MODELS}
    for node in ast.walk(tree):
        if isinstance(node, ast.ImportFrom):
            for alias in node.names:
                if alias.name in SCOPED_MODELS:
                    aliases[alias.asname or alias.name] = alias.name
    return aliases


def _model_of(node, aliases):
    """The scoped model a node names: `Theme`, an alias, or `<anything>.Theme`."""
    if isinstance(node, ast.Name):
        return aliases.get(node.id)
    if isinstance(node, ast.Attribute) and node.attr in SCOPED_MODELS:
        return node.attr
    return None


class _Scanner(ast.NodeVisitor):
    def __init__(self, module, aliases):
        self.module, self.aliases = module, aliases
        self.stack = []
        self.findings = []
        self.parents = {}

    def scan(self, tree):
        for parent in ast.walk(tree):
            for child in ast.iter_child_nodes(parent):
                self.parents[child] = parent
        self.visit(tree)
        return self.findings

    def _function(self):
        return '.'.join([self.module] + self.stack) if self.stack else f'{self.module}.<module>'

    def _scoped(self, name, node):
        self.stack.append(name)
        self.generic_visit(node)
        self.stack.pop()

    def visit_FunctionDef(self, node):
        self._scoped(node.name, node)

    visit_AsyncFunctionDef = visit_FunctionDef

    def visit_ClassDef(self, node):
        self._scoped(node.name, node)

    def visit_Lambda(self, node):
        self._scoped('<lambda>', node)

    def _chain_methods(self, node):
        """Attribute names applied after `node` in its call chain: Theme.objects.a(...).b(...) -> ['a', 'b']."""
        names, current = [], node
        while True:
            parent = self.parents.get(current)
            if isinstance(parent, ast.Attribute) and parent.value is current:
                names.append(parent.attr)
            elif not (isinstance(parent, ast.Call) and parent.func is current):
                return names
            current = parent

    def visit_Attribute(self, node):
        model = _model_of(node.value, self.aliases) if node.attr in MANAGERS else None
        if model is not None:
            methods = self._chain_methods(node)
            if SCOPE not in methods:
                self.findings.append(_Finding(self.module, self._function(), model,
                                              methods[0] if methods else None, node.lineno))
        self.generic_visit(node)

    def visit_Call(self, node):
        # getattr(Theme, 'objects') and friends: never allowed in these modules.
        if (isinstance(node.func, ast.Name) and node.func.id == 'getattr' and node.args
                and _model_of(node.args[0], self.aliases) is not None):
            self.findings.append(_Finding(self.module, self._function(), _model_of(node.args[0], self.aliases),
                                          'getattr', node.lineno))
        self.generic_visit(node)


def scan_source(source, module):
    tree = ast.parse(source)
    return _Scanner(module, _model_aliases(tree)).scan(tree)


def scanned_paths():
    paths = [BASE / name for name in SCANNED_FILES]
    for folder in SCANNED_DIRS:
        paths += [p for p in sorted((BASE / folder).rglob('*.py'))
                  if not SKIPPED_PARTS & set(p.relative_to(BASE / folder).parts)]
    return paths


def module_name(path):
    return '.'.join(path.relative_to(BASE).with_suffix('').parts)


def scan_all():
    findings = []
    for path in scanned_paths():
        findings += scan_source(path.read_text(), module_name(path))
    return findings


class ScannerSelfTests(SimpleTestCase):
    """The scanner must catch every shape it claims to, or the code scan proves nothing."""

    def keys(self, source):
        return sorted((f.function, f.model, f.method) for f in scan_source(source, 'm'))

    def test_flags_unscoped_chains(self):
        source = '\n'.join([
            'from apps.themes.models import Theme, ThemeVersion as TV, StoreThemeReview',
            'from apps.themes import models',
            'def a(t):',
            '    return Theme.objects.filter(pk=1)',
            'def b(t):',
            '    return TV.objects.select_for_update().get(pk=1)',
            'def c(t):',
            '    return models.ThemeUploadJob.objects.all()',
            'def d(t):',
            '    return ThemeVersion._default_manager.filter(pk=1)',
            'def e(t):',
            '    manager = Theme.objects',
            '    return manager.for_store(t)',
            'def f(t):',
            '    return getattr(Theme, "objects")',
            'def g(t):',
            '    return StoreThemeReview.objects.filter(pk=1)',
            'class K:',
            '    def h(self):',
            '        return Theme._base_manager.get(pk=1)',
            'X = TV.objects.count()',
            'def i(t):',
            '    return (lambda: Theme.objects.get(pk=1))()',
        ])
        self.assertEqual(self.keys(source), sorted([
            ('m.a', 'Theme', 'filter'), ('m.b', 'ThemeVersion', 'select_for_update'),
            ('m.c', 'ThemeUploadJob', 'all'), ('m.d', 'ThemeVersion', 'filter'), ('m.e', 'Theme', None),
            ('m.f', 'Theme', 'getattr'), ('m.g', 'StoreThemeReview', 'filter'), ('m.K.h', 'Theme', 'get'),
            ('m.<module>', 'ThemeVersion', 'count'), ('m.i.<lambda>', 'Theme', 'get'),
        ]))

    def test_scoped_chains_pass(self):
        source = '\n'.join([
            'from apps.themes.models import Theme, ThemeVersion, ThemeUploadJob',
            'def a(t):',
            '    Theme.objects.for_store(t).filter(pk=1).first()',
            '    ThemeVersion.objects.for_store(t).select_for_update(of=("self",)).get(pk=1)',
            '    ThemeUploadJob.objects.select_related("theme").for_store(t).count()',
            '    ThemeVersion._default_manager.for_store(t).all()',
            '    TenantThemePin.objects.filter(tenant=t)',  # not a scoped model
        ])
        self.assertEqual(self.keys(source), [])


class StoreCodeScanTests(SimpleTestCase):
    def test_every_store_theme_query_is_scoped(self):
        self.assertTrue(scanned_paths())
        findings = scan_all()
        unexpected = [str(f) for f in findings if f.key not in EXEMPTIONS]
        self.assertEqual(unexpected, [], 'Store-facing code must query store themes through for_store(tenant). '
                                         'If this is a platform-only function, add it to EXEMPTIONS with a reason.')

    def test_every_exemption_is_still_needed(self):
        used = {f.key for f in scan_all()}
        self.assertEqual(sorted(set(EXEMPTIONS) - used), [], 'Remove exemptions that no longer match any code.')

    def test_exempt_functions_are_platform_or_task_code(self):
        # Store views never get an exemption: everything a store request reaches is scoped.
        for function, _model, _method in EXEMPTIONS:
            with self.subTest(function=function):
                self.assertFalse(function.startswith('apps.dashboard.'))


# --- two real stores rendering --------------------------------------------------------------------------------

MARKER_A = 'ACME-TEST-MARKER-STORE-A'
MARKER_B = 'ACME-TEST-MARKER-STORE-B'
STORE_B_SCHEMA = 'acme_test_render_b'
STORE_B_HOST = 'acme-test-render-b.example.test'


class TwoStoreRenderTests(StoreServiceTestCase):
    """Store A (the test tenant) and store B (a second real schema) each pin their own store theme. Each storefront
    shows only its own marker, whichever store renders first, on one process with the real loader stack."""

    @classmethod
    def setUpClass(cls):
        super().setUpClass()
        store_b = Tenant(schema_name=STORE_B_SCHEMA, name='ACME-TEST Render Store B',
                         paid_until=datetime.date(2099, 1, 1), on_trial=False)
        try:
            with schema_context('public'):
                store_b.save(verbosity=0)  # auto_create_schema: builds and migrates the schema
                get_tenant_domain_model().objects.create(tenant=store_b, domain=STORE_B_HOST, is_primary=True)
        except BaseException:
            cls._drop_store_b(store_b)
            super().tearDownClass()
            raise
        cls.store_b = store_b
        if STORE_B_HOST not in settings.ALLOWED_HOSTS:
            settings.ALLOWED_HOSTS += [STORE_B_HOST]

    @classmethod
    def tearDownClass(cls):
        if STORE_B_HOST in settings.ALLOWED_HOSTS:
            settings.ALLOWED_HOSTS.remove(STORE_B_HOST)
        cls._drop_store_b(cls.store_b)
        super().tearDownClass()

    @classmethod
    def _drop_store_b(cls, store_b):
        connection.set_schema_to_public()
        try:
            if store_b.pk is None:
                return
            TenantThemePin.objects.filter(tenant=store_b).delete()
            ThemeUploadJob.objects.filter(tenant=store_b).delete()
            ThemeVersion.objects.filter(theme__owner_tenant=store_b).delete()
            Theme.objects.filter(owner_tenant=store_b).delete()
            get_tenant_domain_model().objects.filter(tenant=store_b).delete()
            store_b.delete(force_drop=True)
        finally:
            connection.set_tenant(cls.tenant)

    def setUp(self):
        super().setUp()
        use_plain_storages(self)
        self.version_a = self.live_store_theme(self.tenant, self.uploader, self.publisher, MARKER_A)
        with as_store(self.store_b):
            from apps.subscriptions.testing import put_on_unlimited_tier
            put_on_unlimited_tier(self.store_b)
            enable_store(self.store_b)
            staff_b = fake_user(880021, PERM_UPLOAD, PERM_PUBLISH)
            self.version_b = self.live_store_theme(self.store_b, staff_b, staff_b, MARKER_B)
            ct.make_products(3, prefix='ACME-TEST-B-PRODUCT')
        ct.make_products(3, prefix='ACME-TEST-A-PRODUCT')

    def live_store_theme(self, tenant, uploader, publisher, marker):
        """Upload (fake scanner), submit, approve on the public schema and pin, all for connection.tenant."""
        job = self.process(self.upload(ct.catalogue_zip(marker), user=uploader))
        self.assertEqual(job.status, ThemeUploadJob.STATUS_SUCCEEDED, job.errors)
        version = ThemeVersion.objects.for_store(tenant).get(theme=job.theme)
        store_services.submit(version, user=uploader)
        with schema_context('public'):
            store_services.approve_store(version, user=platform_superuser())
        version.refresh_from_db()
        services.pin(version, user=publisher, lock_version=None)
        return version

    def storefront(self, tenant):
        """Home (redirected to the catalogue) and the catalogue index, as an anonymous shopper of `tenant`."""
        client = TenantClient(tenant)
        try:
            pages = {}
            for name, url in (('home', reverse('home')), ('catalogue', reverse('catalogue:index'))):
                response = client.get(url, follow=True)
                self.assertEqual(response.status_code, 200, name)
                pages[name] = response
            return pages
        finally:
            connection.set_tenant(self.tenant)  # the tenant middleware leaves the connection on the request's store

    def assert_store_shows(self, tenant, own_version, own_marker, other_marker, own_product, other_product):
        for name, response in self.storefront(tenant).items():
            with self.subTest(store=tenant.schema_name, page=name):
                html = response.content.decode()
                self.assertIn(own_marker, html)
                self.assertNotIn(other_marker, html)
                self.assertIn(own_product, html)
                self.assertNotIn(other_product, html)
                self.assertEqual(response.wsgi_request.theme_served_version_id, own_version.pk)

    def assert_a(self):
        self.assert_store_shows(self.tenant, self.version_a, MARKER_A, MARKER_B, 'ACME-TEST-A-PRODUCT',
                                'ACME-TEST-B-PRODUCT')

    def assert_b(self):
        self.assert_store_shows(self.store_b, self.version_b, MARKER_B, MARKER_A, 'ACME-TEST-B-PRODUCT',
                                'ACME-TEST-A-PRODUCT')

    def test_store_a_first_then_b(self):
        self.assert_a()
        self.assert_b()
        self.assert_a()

    def test_store_b_first_then_a(self):
        self.assert_b()
        self.assert_a()
        self.assert_b()

    def test_each_store_reads_only_its_own_versions(self):
        self.assertEqual(list(ThemeVersion.objects.for_store(self.tenant)), [self.version_a])
        self.assertEqual(list(ThemeVersion.objects.for_store(self.store_b)), [self.version_b])
        self.assertNotEqual(self.version_a.theme.name, self.version_b.theme.name)
