"""Task 14 fix round 1: the theme loader keeps compiled templates per process, keyed by what it read.

Every request still reads the template file from the theme cache folder; the compiled Template is reused only when the
bytes read are the same (path, content digest, template class, engine). A changed file compiles afresh; the cache is
a bounded LRU (THEME_COMPILED_TEMPLATE_CACHE_SIZE). All data is obviously fake (ACME-TEST).
"""
from pathlib import Path
from unittest import mock

from django.template import Template
from django.template.loader import get_template
from django.test import SimpleTestCase, override_settings

from apps.themes import compiled_cache, loader as theme_loader, resolver
from apps.themes.models import Theme
from apps.themes.safe_template import StoreTierTemplate
from apps.themes.tests.test_store_performance import TierComparisonTestCase

CARD = 'oscar/catalogue/partials/product.html'
LISTING = 'oscar/catalogue/browse.html'


class CompiledCounter:
    """Counts compile_nodelist calls of both template classes."""

    def __init__(self, test):
        self.calls = []
        for cls in (Template, StoreTierTemplate):
            original = cls.compile_nodelist

            def counted(template, _original=original, _cls=cls):
                self.calls.append((_cls.__name__, getattr(template.origin, 'name', None)))
                return _original(template)
            patcher = mock.patch.object(cls, 'compile_nodelist', counted)
            patcher.start()
            test.addCleanup(patcher.stop)

    def count(self, path):
        return sum(1 for _cls, name in self.calls if name == path)


class LoaderCompiledCacheTests(TierComparisonTestCase):
    def setUp(self):
        super().setUp()
        compiled_cache.clear()
        self.addCleanup(compiled_cache.clear)
        self.counter = CompiledCounter(self)

    def request_load(self, version, name=CARD):
        """get_template as one request would: the active version and a fresh per-request state."""
        active = resolver._active.set(version)
        state = resolver._state.set(resolver.new_request_state())
        try:
            return get_template(name).template
        finally:
            resolver._state.reset(state)
            resolver._active.reset(active)

    def test_a_second_request_reuses_the_compiled_template(self):
        for version in (self.platform_version, self.store_version):
            with self.subTest(tier=version.theme.tier):
                first = self.request_load(version)
                with mock.patch.object(theme_loader.ThemeTemplateLoader, 'get_contents',
                                       autospec=True, side_effect=theme_loader.ThemeTemplateLoader.get_contents) as read:
                    second = self.request_load(version)
                self.assertIs(second, first)
                self.assertEqual(self.counter.count(first.origin.name), 1)
                self.assertTrue(read.called, 'the file is still read on every request')

    def test_tiers_and_versions_never_share_an_entry(self):
        platform = self.request_load(self.platform_version)
        store = self.request_load(self.store_version)
        self.assertIsNot(platform, store)
        self.assertNotEqual(platform.origin.name, store.origin.name)
        self.assertIs(type(store), StoreTierTemplate)
        self.assertIs(type(platform), Template)
        self.assertEqual(self.store_version.theme.tier, Theme.TIER_STORE)

    def test_a_changed_file_is_compiled_afresh(self):
        for version in (self.platform_version, self.store_version):
            with self.subTest(tier=version.theme.tier):
                first = self.request_load(version, LISTING)
                path = Path(first.origin.name)
                original = path.read_bytes()
                self.addCleanup(path.write_bytes, original)
                path.write_bytes(original.replace(b'acme-test-marker', b'acme-test-changed-marker'))
                second = self.request_load(version, LISTING)
                self.assertIsNot(second, first)
                self.assertIn('acme-test-changed-marker', second.source)
                self.assertEqual(self.counter.count(str(path)), 2)
                path.write_bytes(original)  # and back: the original content is still the cached entry
                self.assertIs(self.request_load(version, LISTING), first)

    @override_settings(THEME_COMPILED_TEMPLATE_CACHE_SIZE=2)
    def test_the_cache_is_bounded(self):
        names = (CARD, LISTING, 'oscar/catalogue/partials/stock_record.html')
        loaded = [self.request_load(self.store_version, name) for name in names]
        self.assertLessEqual(compiled_cache.size(), 2)
        self.assertIs(self.request_load(self.store_version, names[2]), loaded[2])  # newest kept
        self.assertIsNot(self.request_load(self.store_version, names[0]), loaded[0])  # oldest evicted


class LruTests(SimpleTestCase):
    def setUp(self):
        compiled_cache.clear()
        self.addCleanup(compiled_cache.clear)

    @override_settings(THEME_COMPILED_TEMPLATE_CACHE_SIZE=3)
    def test_least_recently_used_goes_first(self):
        for key in 'abc':
            compiled_cache.put(key, key.upper())
        self.assertEqual(compiled_cache.get('a'), 'A')  # a is now the most recent
        compiled_cache.put('d', 'D')
        self.assertEqual(compiled_cache.size(), 3)
        self.assertIsNone(compiled_cache.get('b'))
        self.assertEqual([compiled_cache.get(key) for key in 'acd'], ['A', 'C', 'D'])

    @override_settings(THEME_COMPILED_TEMPLATE_CACHE_SIZE=0)
    def test_size_zero_keeps_nothing(self):
        compiled_cache.put('a', 'A')
        self.assertEqual(compiled_cache.size(), 0)
        self.assertIsNone(compiled_cache.get('a'))

    def test_default_size(self):
        from django.conf import settings
        self.assertEqual(settings.THEME_COMPILED_TEMPLATE_CACHE_SIZE, 512)
