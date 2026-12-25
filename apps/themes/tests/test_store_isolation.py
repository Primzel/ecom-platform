"""Store isolation: a code scan for unscoped store-theme queries, and two real stores rendering their own storefronts
(AC-3, AC-4, SC-4). All data is obviously fake (ACME-TEST).

The code scan parses the store-facing modules with `ast` and fails on any `Theme` / `ThemeVersion` /
`ThemeUploadJob` (or `StoreThemeReview`, a ThemeVersion proxy) manager chain that does not go through `.for_store(`:
`.objects`, `._default_manager` and `._base_manager`, however the model was imported (aliases, `models.Theme`) and
`getattr(Model, ...)`. Platform-only functions are exempt one chain at a time (function + model + manager method), each
with its reason; a new unscoped chain, or a known one moved to another function, fails, and so does an exemption that
no longer matches anything. The scan fails closed: a manager (or `get_queryset`) reached on anything but a directly
imported name (`self.model.objects`, `type(x).objects`, `apps.get_model(...).objects`, a local variable) is a finding
too, as model `?`, since the scan cannot tell which model it is.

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
SCANNED_FILES = ('apps/themes/store_services.py', 'apps/themes/tasks.py', 'apps/themes/operations.py')
SKIPPED_PARTS = frozenset({'tests', 'migrations'})  # tests build cross-store rows on purpose; migrations hold no queries
SCOPED_MODELS = frozenset({'Theme', 'ThemeVersion', 'ThemeUploadJob', 'StoreThemeReview'})
MANAGERS = frozenset({'objects', '_default_manager', '_base_manager'})
OPAQUE_ACCESSORS = MANAGERS | {'get_queryset'}
OPAQUE = '?'  # the model behind an opaque receiver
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
    ('apps.themes.store_services._publish_approved', 'ThemeVersion', 'select_related'):
        'on-commit hook of approve_store (platform): publishes the assets of the version just approved',
    ('apps.themes.operations.takedown', 'ThemeVersion', 'select_for_update'):
        'platform incident takedown (public schema, platform permission): any store\'s version, by id',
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


def _imported_names(tree):
    """Names bound by an import anywhere in the module (`from m import X [as Y]`, `import m [as n]`) or by a class
    statement: receivers the scan can name. Everything else (self.model, type(x), calls, locals) is opaque."""
    names = set()
    for node in ast.walk(tree):
        if isinstance(node, ast.ImportFrom):
            names.update(alias.asname or alias.name for alias in node.names)
        elif isinstance(node, ast.Import):
            names.update((alias.asname or alias.name).split('.')[0] for alias in node.names)
        elif isinstance(node, ast.ClassDef):
            names.add(node.name)
    return names


def _direct(node, imported):
    """`X` or `module.X` with X / module bound by an import: a receiver the scan can name."""
    if isinstance(node, ast.Name):
        return node.id in imported
    return isinstance(node, ast.Attribute) and isinstance(node.value, ast.Name) and node.value.id in imported


def _model_of(node, aliases):
    """The scoped model a node names: `Theme`, an alias, or `<anything>.Theme`."""
    if isinstance(node, ast.Name):
        return aliases.get(node.id)
    if isinstance(node, ast.Attribute) and node.attr in SCOPED_MODELS:
        return node.attr
    return None


class _Scanner(ast.NodeVisitor):
    def __init__(self, module, aliases, imported=frozenset()):
        self.module, self.aliases, self.imported = module, aliases, imported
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
        if node.attr in OPAQUE_ACCESSORS:
            model = _model_of(node.value, self.aliases)
            if model is None and not _direct(node.value, self.imported):
                model = OPAQUE  # fail closed: it could be a store-theme model
            if model is not None and node.attr in MANAGERS or model == OPAQUE:
                methods = self._chain_methods(node)
                if SCOPE not in methods:
                    method = methods[0] if methods else None
                    if node.attr == 'get_queryset':
                        method = 'get_queryset'
                    self.findings.append(_Finding(self.module, self._function(), model, method, node.lineno))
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
    return _Scanner(module, _model_aliases(tree), _imported_names(tree)).scan(tree)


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
            'from apps.themes.models import Theme, ThemeVersion, ThemeUploadJob, TenantThemePin',
            'def a(t):',
            '    Theme.objects.for_store(t).filter(pk=1).first()',
            '    ThemeVersion.objects.for_store(t).select_for_update(of=("self",)).get(pk=1)',
            '    ThemeUploadJob.objects.select_related("theme").for_store(t).count()',
            '    ThemeVersion._default_manager.for_store(t).all()',
            '    TenantThemePin.objects.filter(tenant=t)',  # not a scoped model
        ])
        self.assertEqual(self.keys(source), [])

    def test_opaque_receivers_fail_closed(self):
        source = '\n'.join([
            'from django.apps import apps',
            'from apps.themes.models import TenantThemePin',
            'def a(self):',
            '    return self.model.objects.filter(pk=1)',
            'def b(x):',
            '    return type(x).objects.get(pk=1)',
            'def c():',
            '    return apps.get_model("themes", "Theme").objects.all()',
            'def d():',
            '    model = TenantThemePin',
            '    return model._default_manager.count()',
            'def e(self):',
            '    return self.get_queryset()',
            'def f(t):',
            '    return self.model.objects.for_store(t).get(pk=1)',  # scoped: passes whatever the model
            'def g(t):',
            '    return TenantThemePin.objects.filter(tenant=t)',  # a directly imported model: nameable, not scoped
        ])
        self.assertEqual(self.keys(source), sorted([
            ('m.a', OPAQUE, 'filter'), ('m.b', OPAQUE, 'get'), ('m.c', OPAQUE, 'all'), ('m.d', OPAQUE, 'count'),
            ('m.e', OPAQUE, 'get_queryset'),
        ]))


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

    def test_identical_files_in_two_stores_never_share_a_compiled_template(self):
        """Store B uploads a theme whose template files are byte-identical to store A's (only the theme name in
        theme.json differs: B already has a 1.0.0 of A's name). The compiled-template cache keys by path as well as
        content, so each store renders its own version's compiled templates, never the other store's objects."""
        from apps.themes import compiled_cache
        compiled_cache.clear()
        self.addCleanup(compiled_cache.clear)
        with as_store(self.store_b):
            staff_b = fake_user(880022, PERM_UPLOAD, PERM_PUBLISH)
            job = self.process(self.upload(ct.catalogue_zip(MARKER_A, name='acme-test-catalogue-twin'), user=staff_b))
            self.assertEqual(job.status, ThemeUploadJob.STATUS_SUCCEEDED, job.errors)
            twin = ThemeVersion.objects.for_store(self.store_b).get(theme=job.theme)
            store_services.submit(twin, user=staff_b)
            with schema_context('public'):
                store_services.approve_store(twin, user=platform_superuser())
            twin.refresh_from_db()
            services.pin(twin, user=staff_b, lock_version=services.current_pin(self.store_b).lock_version)
        listings = {}
        for _ in range(2):  # twice each: the second requests are served from the cache
            for tenant, version in ((self.tenant, self.version_a), (self.store_b, twin)):
                response = self.storefront(tenant)['catalogue']
                self.assertEqual(response.wsgi_request.theme_served_version_id, version.pk)
                self.assertIn(MARKER_A, response.content.decode())
                listing = next(t for t in response.templates if t.name == 'oscar/catalogue/browse.html')
                self.assertEqual(listings.setdefault(tenant.pk, listing).origin.name, listing.origin.name)
                listings[tenant.pk] = listing
        store_a_listing, store_b_listing = listings[self.tenant.pk], listings[self.store_b.pk]
        self.assertIsNot(store_a_listing, store_b_listing)
        self.assertNotEqual(store_a_listing.origin.name, store_b_listing.origin.name)
        self.assertEqual(store_a_listing.source, store_b_listing.source)  # same bytes, different files
