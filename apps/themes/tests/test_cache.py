import tempfile
import threading
import time
from pathlib import Path

from django.test import SimpleTestCase, override_settings

from apps.themes.cache import LocalThemeCache
from apps.themes.errors import SignatureInvalid, ThemeUnavailable
from apps.themes.package import sha256
from apps.themes.store.filesystem import FileSystemStore
from apps.themes.tests.helpers import TestKeys, publish_fixture, unsaved_version

KEYS = TestKeys()


class CountingStore:
    def __init__(self, inner, delay=0):
        self.inner, self.delay, self.calls = inner, delay, 0

    def get(self, name, version):
        self.calls += 1
        time.sleep(self.delay)
        return self.inner.get(name, version)


class FailingStore:
    def get(self, name, version):
        raise ConnectionError('ACME-TEST store down')


@override_settings(THEME_TRUSTED_KEYS=KEYS.trusted)
class CacheTests(SimpleTestCase):
    def setUp(self):
        self.store = FileSystemStore(tempfile.mkdtemp(prefix='acme-test-store-'))
        _, self.package, _ = publish_fixture(self.store, KEYS)
        self.version = unsaved_version(sha256=sha256(self.package))
        self.root = Path(tempfile.mkdtemp(prefix='acme-test-cache-'))

    def test_fetches_once(self):
        store = CountingStore(self.store)
        cache = LocalThemeCache(self.root, store)
        folder = cache.ensure(self.version)
        self.assertEqual(folder, self.root / 'acme-test-theme' / '1.0.0')
        self.assertTrue((folder / 'templates/acme_test/hello.html').is_file())
        self.assertEqual(cache.ensure(self.version), folder)
        self.assertEqual(LocalThemeCache(self.root, store).ensure(self.version), folder)  # another process
        self.assertEqual(store.calls, 1)

    def test_checksum_mismatch(self):
        self.version.sha256 = '0' * 64
        with self.assertLogs('primzel.audit') as logs, self.assertRaises(ThemeUnavailable):
            LocalThemeCache(self.root, self.store).ensure(self.version)
        self.assertIn('result=error:checksum', logs.output[0])
        self.assertFalse((self.root / 'acme-test-theme' / '1.0.0').exists())

    def test_tampered_signature(self):
        package, _ = self.store.get('acme-test-theme', '1.0.0')
        publish_fixture(self.store, KEYS, version='1.0.1', key='partner')  # signed with the wrong tier's key
        version = unsaved_version(version='1.0.1', sha256=sha256(self.store.get('acme-test-theme', '1.0.1')[0]))
        with self.assertLogs('primzel.audit') as logs, self.assertRaises(SignatureInvalid):
            LocalThemeCache(self.root, self.store).ensure(version)
        self.assertIn('result=error:signature', logs.output[0])
        self.assertFalse((self.root / 'acme-test-theme' / '1.0.1').exists())

    def test_store_failure(self):
        with self.assertLogs('primzel.audit'), self.assertRaises(ThemeUnavailable):
            LocalThemeCache(self.root, FailingStore()).ensure(self.version)

    def test_missing_version(self):
        with self.assertLogs('primzel.audit'), self.assertRaises(ThemeUnavailable):
            LocalThemeCache(self.root, self.store).ensure(unsaved_version(version='9.9.9', sha256='0' * 64))

    def test_concurrent_ensure_unpacks_once(self):
        store = CountingStore(self.store, delay=0.2)
        results = []
        threads = [threading.Thread(target=lambda: results.append(LocalThemeCache(self.root, store).ensure(self.version)))
                   for _ in range(3)]
        for thread in threads:
            thread.start()
        for thread in threads:
            thread.join()
        self.assertEqual(store.calls, 1)
        self.assertEqual(len(set(results)), 1)

    def test_leftover_staging_is_cleaned(self):
        stale = self.root / 'acme-test-theme' / '.tmp-1.0.0-deadbeef'
        stale.mkdir(parents=True)
        LocalThemeCache(self.root, self.store).ensure(self.version)
        self.assertFalse(stale.exists())

    def test_incomplete_folder_is_replaced(self):
        partial = self.root / 'acme-test-theme' / '1.0.0'
        partial.mkdir(parents=True)
        (partial / 'junk.html').write_text('x')
        folder = LocalThemeCache(self.root, self.store).ensure(self.version)
        self.assertFalse((folder / 'junk.html').exists())
        self.assertTrue((folder / '.ok').is_file())
