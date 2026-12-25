"""Store-tier themes add no shopper queries and at most 3% render time on the catalogue page. All data is obviously
fake (ACME-TEST).

Both comparisons use the same files (fixtures/acme-test-catalogue-theme) twice: installed as a platform-tier theme,
and uploaded through the store pipeline as a store-tier theme. The only difference is the tier, so any extra query or
render time is the store-tier machinery (the resolver, the loader's StoreTierTemplate and the render guard).

The render budget is tagged `perf`. It renders the catalogue listing with a context captured from a real request,
interleaving the two tiers so drift in machine load hits both alike, and compares the medians.
"""
import gc
import statistics
import time
from unittest import mock

from django.db import connection
from django.template import Context
from django.template.loader import get_template
from django.test import tag
from django.test.utils import CaptureQueriesContext
from django.urls import reverse
from django_tenants.test.client import TenantClient
from django_tenants.utils import schema_context

from apps.themes import resolver, store_services
from apps.themes.loader import ThemeTemplateLoader
from apps.themes.models import TenantThemePin, Theme, ThemeUploadJob, ThemeVersion
from apps.themes.testing import platform_superuser
from apps.themes.tests import catalogue_theme as ct
from apps.themes.tests.test_store_services import StoreServiceTestCase
from apps.themes.tests.test_views import use_plain_storages

MARKER = 'ACME-TEST-MARKER-CATALOGUE'
PLATFORM_NAME = 'acme-test-catalogue-platform'
LISTING = 'oscar/catalogue/browse.html'
PRODUCTS = 12
RENDERS = 200
WARMUP = 20
TRIALS = 3
BUDGET = 1.03


class TierComparisonTestCase(StoreServiceTestCase):
    @classmethod
    def setUpClass(cls):
        super().setUpClass()
        source = ct.catalogue_source(MARKER, PLATFORM_NAME)
        try:
            cls.platform_version = cls.install_theme(source, tenant=cls.tenant)
        finally:
            ct.remove_source(source)

    def setUp(self):
        super().setUp()
        use_plain_storages(self)
        self.products = ct.make_products(PRODUCTS)
        job = self.process(self.upload(ct.catalogue_zip(MARKER)))
        self.assertEqual(job.status, ThemeUploadJob.STATUS_SUCCEEDED, job.errors)
        version = self.version_of(job)
        store_services.submit(version, user=self.uploader)
        with schema_context('public'), self.captureOnCommitCallbacks(execute=True):  # warms the cache on commit
            store_services.approve_store(version, user=platform_superuser())
        version.refresh_from_db()
        self.store_version = version
        self.assertEqual((self.platform_version.theme.tier, self.store_version.theme.tier),
                         (Theme.TIER_PLATFORM, Theme.TIER_STORE))

    def pin(self, version):
        TenantThemePin.objects.update_or_create(tenant=self.tenant, defaults={'version': version})


class ShopperQueryCountTests(TierComparisonTestCase):
    def warm_client(self, url, version):
        """An anonymous shopper client that has already made one request with `version` pinned (per-process caches,
        cookies and the theme cache are warm)."""
        self.pin(version)
        client = TenantClient(self.tenant)
        client.get(url, follow=True)
        return client

    def assert_served(self, response, version):
        self.assertEqual(response.status_code, 200)
        self.assertEqual(response.wsgi_request.theme_served_version_id, version.pk)

    def test_home_and_catalogue_queries_are_the_same_for_both_tiers(self):
        for name, url in (('home', reverse('home')), ('catalogue', reverse('catalogue:index'))):
            with self.subTest(page=name):
                client = self.warm_client(url, self.platform_version)
                with CaptureQueriesContext(connection) as platform:
                    platform_response = client.get(url)
                # Count now: captured_queries is a view of connection.queries_log, which the next request resets.
                expected = len(platform)
                client = self.warm_client(url, self.store_version)
                with self.assertNumQueries(expected):
                    store_response = client.get(url)
                self.assertEqual(platform_response.status_code, store_response.status_code)
                if name == 'catalogue':
                    self.assert_served(platform_response, self.platform_version)
                    self.assert_served(store_response, self.store_version)
                    for response in (platform_response, store_response):
                        self.assertContains(response, MARKER)
                        self.assertContains(response, self.products[0].title)
                print(f'\nshopper queries on {name}: platform tier {expected}, store tier {expected}')

    def test_first_request_after_approval_adds_no_queries(self):
        """The cache was warmed when the approval committed: a new shopper's first request with the store theme costs
        what a new shopper's first request with the platform theme does."""
        url = reverse('catalogue:index')
        self.warm_client(url, self.platform_version)  # per-process caches only; the measured clients are new
        self.pin(self.platform_version)
        with CaptureQueriesContext(connection) as platform:
            TenantClient(self.tenant).get(url)
        expected = len(platform)
        self.pin(self.store_version)
        with self.assertNumQueries(expected):
            response = TenantClient(self.tenant).get(url)
        self.assert_served(response, self.store_version)
        self.assertContains(response, MARKER)


class LoaderRequestMemoTests(TierComparisonTestCase):
    """Within one request the theme loader reads and checks each template file once ({% render_product %} loads the
    product card for every product). Across requests the file is read again; the same bytes reuse the compiled template
    (apps.themes.compiled_cache, see test_compiled_cache)."""

    def load(self, version, name='oscar/catalogue/partials/product.html', state=True):
        active = resolver._active.set(version)
        token = resolver._state.set(resolver.new_request_state()) if state is True else None
        try:
            return get_template(name).template, get_template(name).template
        finally:
            if token is not None:
                resolver._state.reset(token)
            resolver._active.reset(active)

    def test_same_request_reuses_the_compiled_template(self):
        for version in (self.platform_version, self.store_version):
            with self.subTest(tier=version.theme.tier):
                with mock.patch.object(ThemeTemplateLoader, 'get_contents', autospec=True,
                                       side_effect=ThemeTemplateLoader.get_contents) as read:
                    first, second = self.load(version)
                self.assertIs(first, second)
                self.assertEqual(read.call_count, 1, 'one read per file per request')
                with mock.patch.object(ThemeTemplateLoader, 'get_contents', autospec=True,
                                       side_effect=ThemeTemplateLoader.get_contents) as read:
                    self.load(version)
                    self.load(version, state=False)
                self.assertEqual(read.call_count, 3, 'every other request, and every load outside one, reads again')

    def test_memo_is_keyed_by_file_so_versions_never_mix(self):
        token = resolver._state.set(resolver.new_request_state())
        try:
            loaded = {}
            for version in (self.platform_version, self.store_version):
                active = resolver._active.set(version)
                try:
                    loaded[version.theme.tier] = get_template('oscar/catalogue/partials/product.html').template
                finally:
                    resolver._active.reset(active)
        finally:
            resolver._state.reset(token)
        self.assertIsNot(loaded[Theme.TIER_PLATFORM], loaded[Theme.TIER_STORE])
        self.assertEqual(type(loaded[Theme.TIER_STORE]).__name__, 'StoreTierTemplate')
        self.assertEqual(type(loaded[Theme.TIER_PLATFORM]).__name__, 'Template')


@tag('perf')
class CatalogueRenderBudgetTests(TierComparisonTestCase):
    def captured_context(self):
        """The listing's top-level context from a real catalogue request: view data plus context processors."""
        self.pin(self.platform_version)
        response = TenantClient(self.tenant).get(reverse('catalogue:index'))
        self.assertEqual(response.templates[0].name, LISTING)
        return response.context[0].flatten(), response.wsgi_request

    def renderer(self, version, values, request):
        """A function that renders the listing once with `version` active and returns (seconds, html). The top
        template is compiled once; what it extends and includes loads as on every request (the theme loader reads each
        file every request; identical bytes reuse the compiled template, apps.themes.compiled_cache)."""
        def render():
            active = resolver._active.set(version)
            state = resolver._state.set(resolver.new_request_state())
            try:
                context = Context(values)
                context.request = request
                started = time.perf_counter()
                html = template.render(context)
                return time.perf_counter() - started, html
            finally:
                resolver._state.reset(state)
                resolver._active.reset(active)

        active = resolver._active.set(version)
        try:
            template = get_template(LISTING).template
        finally:
            resolver._active.reset(active)
        expected = 'StoreTierTemplate' if version.theme.tier == Theme.TIER_STORE else 'Template'
        self.assertEqual(type(template).__name__, expected)
        return render

    def trial(self, platform, store):
        """(platform times, store times) of RENDERS interleaved pairs, index-aligned, with the garbage collector off
        while timing (a collection landing in one tier's render is noise, not cost)."""
        platform_times, store_times = [], []
        gc.collect()
        gc.disable()
        try:
            for index in range(RENDERS):
                # Alternate which tier goes first, so neither always runs on a just-warmed CPU cache.
                pair = (platform, store) if index % 2 == 0 else (store, platform)
                for render in pair:
                    (platform_times if render is platform else store_times).append(render()[0])
        finally:
            gc.enable()
        return platform_times, store_times

    def test_store_tier_catalogue_render_within_three_percent(self):
        values, request = self.captured_context()
        platform = self.renderer(self.platform_version, values, request)
        store = self.renderer(self.store_version, values, request)
        for render in (platform, store):
            _seconds, html = render()
            self.assertIn(MARKER, html)
            self.assertIn(self.products[0].title, html)
        for _ in range(WARMUP):
            platform()
            store()
        pair_ratios, trial_ratios = [], []
        for index in range(1, TRIALS + 1):
            platform_times, store_times = self.trial(platform, store)
            ratios = [s / p for p, s in zip(platform_times, store_times)]
            pair_ratios += ratios
            trial_ratios.append(statistics.median(store_times) / statistics.median(platform_times))
            print(f'\nstore-tier render budget, trial {index}: platform median '
                  f'{statistics.median(platform_times) * 1000:.3f} ms, store median '
                  f'{statistics.median(store_times) * 1000:.3f} ms, ratio of medians {trial_ratios[-1]:.4f}, '
                  f'median pair ratio {statistics.median(ratios):.4f}')
        # The budget is asserted on the median over every pair of all trials together: each pair's two renders run
        # back to back, so machine drift mostly cancels inside a pair, and the median of TRIALS * RENDERS pair ratios
        # is robust to outliers without selecting a favourable trial.
        ratio = statistics.median(pair_ratios)
        print(f'store-tier render budget: median pair ratio {ratio:.4f} over {len(pair_ratios)} pairs '
              f'(median of trial ratios {statistics.median(trial_ratios):.4f}; budget {BUDGET})')
        self.assertLessEqual(ratio, BUDGET,
                             f'store-tier catalogue render is {ratio:.4f}x the platform render (budget {BUDGET}x)')
