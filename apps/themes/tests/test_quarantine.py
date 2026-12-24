import io
import os
import tempfile
import uuid
from pathlib import Path

from django.core.checks import Error
from django.test import SimpleTestCase, override_settings

from apps.themes import quarantine
from apps.themes.checks import check_quarantine_location
from apps.themes.errors import PackageInvalid
from apps.themes.quarantine import FileSystemQuarantine, S3Quarantine, get_quarantine, tenant_of
from apps.themes.tests.test_store import localstack_endpoint


class QuarantineContract:
    def make_quarantine(self):
        raise NotImplementedError

    def setUp(self):
        self.q = self.make_quarantine()

    def test_round_trip(self):
        key = self.q.put(7, io.BytesIO(b'ACME-TEST zip'), 1024)
        self.assertTrue(key.startswith('7/'))
        self.assertEqual(tenant_of(key), 7)
        self.assertEqual(self.q.get(key), b'ACME-TEST zip')
        self.assertIn(key, self.q.older_than(0))
        self.q.delete(key)
        with self.assertRaises(PackageInvalid):
            self.q.get(key)

    def test_over_limit_raises_and_leaves_nothing(self):
        with self.assertRaises(PackageInvalid) as ctx:
            self.q.put(7, io.BytesIO(b'x' * 3 * 1024 * 1024), 1024 * 1024)
        self.assertIn('larger than 1 MB', str(ctx.exception))
        self.assertEqual(self.q.older_than(0), [])
        self.assertEqual(self.leftovers(), [])

    def test_exactly_at_limit_is_accepted(self):
        key = self.q.put(7, io.BytesIO(b'x' * 100), 100)
        self.assertEqual(len(self.q.get(key)), 100)

    def test_keys_start_with_tenant(self):
        for tenant in (1, 42, 123456):
            self.assertTrue(self.q.put(tenant, io.BytesIO(b'a'), 10).startswith(f'{tenant}/'))

    def test_bad_tenant_ids(self):
        for bad in (0, -1, True, '7', 1.5, None):
            with self.assertRaises(PackageInvalid):
                self.q.put(bad, io.BytesIO(b'a'), 10)

    def test_crafted_keys_rejected(self):
        for bad in ('../x', '7/../../etc/passwd', '/etc/passwd', f'7/{"a" * 32}.zip/', f'07/{"a" * 32}.zip'):
            with self.assertRaises(PackageInvalid):
                self.q.get(bad)
            with self.assertRaises(PackageInvalid):
                self.q.delete(bad)

    def test_delete_missing_is_quiet(self):
        self.q.delete(f'7/{uuid.uuid4().hex}.zip')


class FileSystemQuarantineTests(QuarantineContract, SimpleTestCase):
    def make_quarantine(self):
        self.root = Path(tempfile.mkdtemp(prefix='acme-test-quarantine-')) / 'q'
        return FileSystemQuarantine(self.root)

    def leftovers(self):
        return [p for p in self.root.rglob('*') if p.is_file()]

    def test_permissions(self):
        key = self.q.put(7, io.BytesIO(b'a'), 10)
        self.assertEqual(os.stat(self.root).st_mode & 0o777, 0o700)
        self.assertEqual(os.stat(self.root / key).st_mode & 0o777, 0o600)

    def test_older_than_uses_mtime_and_ignores_junk(self):
        key = self.q.put(7, io.BytesIO(b'a'), 10)
        (self.root / '7' / 'junk.txt').write_bytes(b'x')
        self.assertEqual(self.q.older_than(1), [])
        os.utime(self.root / key, (0, 0))
        self.assertEqual(self.q.older_than(1), [key])

    def test_get_rejects_symlink_escape(self):
        key = f'7/{uuid.uuid4().hex}.zip'
        outside = Path(tempfile.mkdtemp(prefix='acme-test-outside-')) / 'secret'
        outside.write_bytes(b'ACME-TEST secret')
        (self.root / '7').mkdir(parents=True, exist_ok=True)
        os.symlink(outside, self.root / key)
        with self.assertRaises(PackageInvalid):
            self.q.get(key)


class FileSystemHardeningTests(SimpleTestCase):
    def setUp(self):
        self.root = Path(tempfile.mkdtemp(prefix='acme-test-quarantine-')) / 'q'
        self.q = FileSystemQuarantine(self.root)

    def test_symlinked_tenant_dir_refused(self):
        outside = Path(tempfile.mkdtemp(prefix='acme-test-outside-'))
        self.root.mkdir(mode=0o700, parents=True)
        os.symlink(outside, self.root / '7')
        with self.assertRaises(PackageInvalid):
            self.q.put(7, io.BytesIO(b'a'), 10)
        self.assertEqual(list(outside.iterdir()), [])

    def test_tenant_dir_mode_fixed(self):
        (self.root / '7').mkdir(mode=0o755, parents=True)
        self.q.put(7, io.BytesIO(b'a'), 10)
        self.assertEqual(os.stat(self.root / '7').st_mode & 0o777, 0o700)

    def test_stale_temp_files_separate_from_older_than(self):
        self.q.put(7, io.BytesIO(b'a'), 10)
        orphan = self.root / '7' / '.tmp-orphan'
        orphan.write_bytes(b'x')
        self.assertEqual(self.q.stale_temp_files(1), [])
        os.utime(orphan, (0, 0))
        self.assertEqual(self.q.stale_temp_files(1), ['7/.tmp-orphan'])
        os.utime(self.root / '7' / '.tmp-orphan', (0, 0))
        self.assertEqual(self.q.older_than(1), [])

    def test_delete_temp_removes_only_tmp_files(self):
        key = self.q.put(7, io.BytesIO(b'a'), 10)
        orphan = self.root / '7' / '.tmp-orphan'
        orphan.write_bytes(b'x')
        self.q.delete_temp('7/.tmp-orphan')
        self.q.delete_temp('7/.tmp-orphan')  # already gone: fine
        self.assertFalse(orphan.exists())
        for bad in (key, '../7/.tmp-x', '7/../.tmp-x', '7/.tmp-../x', '0/.tmp-x', '/etc/passwd', None, '7/.tmp-a/b'):
            with self.assertRaises(PackageInvalid):
                self.q.delete_temp(bad)
        self.assertEqual(self.q.get(key), b'a')

    def test_older_than_tolerates_vanishing_file(self):
        key = self.q.put(7, io.BytesIO(b'a'), 10)
        real = Path.stat

        def flaky(path, *args, **kwargs):
            if path.name == key.split('/')[1]:
                raise FileNotFoundError
            return real(path, *args, **kwargs)
        from unittest import mock
        with mock.patch.object(Path, 'stat', flaky):
            self.assertEqual(self.q.older_than(0), [])


class S3QuarantineTests(QuarantineContract, SimpleTestCase):
    @classmethod
    def setUpClass(cls):
        super().setUpClass()
        cls.endpoint = localstack_endpoint()
        if not cls.endpoint:
            raise cls.skipTest(cls, 'LocalStack is not reachable')

    def make_quarantine(self):
        bucket = f'acme-test-quarantine-{uuid.uuid4().hex[:12]}'
        q = S3Quarantine(bucket, 'quarantine', self.endpoint)
        q.client.create_bucket(Bucket=bucket, CreateBucketConfiguration={
            'LocationConstraint': q.client.meta.region_name}
            if q.client.meta.region_name not in (None, 'us-east-1') else {})
        return q

    def leftovers(self):
        return self.q.older_than(0)

    def test_get_cap_enforced_even_if_content_length_lies(self):
        from unittest import mock
        key = self.q.put(7, io.BytesIO(b'x' * 100), 1000)
        real = self.q.client.get_object

        def lying(**kwargs):
            response = real(**kwargs)
            response['ContentLength'] = 1
            return response
        with override_settings(THEME_MAX_UNPACKED_BYTES=10, THEME_CLAMD_STREAM_MAX_BYTES=10), \
                mock.patch.object(self.q.client, 'get_object', lying):
            with self.assertRaises(PackageInvalid):
                self.q.get(key)

    def test_oversized_object_refused_on_get(self):
        key = self.q.put(7, io.BytesIO(b'x' * 100), 1000)
        with override_settings(THEME_MAX_UNPACKED_BYTES=10, THEME_CLAMD_STREAM_MAX_BYTES=10):
            with self.assertRaises(PackageInvalid):
                self.q.get(key)


class TenantOfTests(SimpleTestCase):
    def test_valid(self):
        self.assertEqual(tenant_of(f'12/{"a" * 32}.zip'), 12)

    def test_invalid(self):
        for bad in ('../x', '', '0/' + 'a' * 32 + '.zip', '1/' + 'A' * 32 + '.zip', '1/' + 'a' * 31 + '.zip',
                    '1/' + 'a' * 32 + '.zip\n', '1/x/' + 'a' * 32 + '.zip', None, 5):
            with self.assertRaises(PackageInvalid):
                tenant_of(bad)


class GetQuarantineTests(SimpleTestCase):
    def test_file_default_and_s3(self):
        with override_settings(THEME_QUARANTINE='file:///tmp/acme-test-q'):
            self.assertIsInstance(get_quarantine(), FileSystemQuarantine)
        with override_settings(THEME_QUARANTINE='s3://acme-test-bucket/q?endpoint=http://s3.example.test:4566'):
            q = get_quarantine()
            self.assertIsInstance(q, S3Quarantine)
            self.assertEqual(q.prefix, 'q')


class QuarantineCheckTests(SimpleTestCase):
    def run_check(self, **settings_):
        base = dict(THEME_STORE='file:///srv/acme-test/store', THEME_QUARANTINE='file:///srv/acme-test/quarantine',
                    STATIC_ROOT='/srv/acme-test/static', MEDIA_ROOT='/srv/acme-test/media')
        base.update(settings_)
        with override_settings(**base):
            return check_quarantine_location()

    def test_ok(self):
        self.assertEqual(self.run_check(), [])

    def test_same_and_nested_file_paths(self):
        for q in ('file:///srv/acme-test/store', 'file:///srv/acme-test/store/q', 'file:///srv/acme-test'):
            self.assertEqual([e.id for e in self.run_check(THEME_QUARANTINE=q)], ['themes.E002'], q)

    def test_under_static_or_media(self):
        self.assertEqual(len(self.run_check(THEME_QUARANTINE='file:///srv/acme-test/static/q')), 1)
        self.assertEqual(len(self.run_check(THEME_QUARANTINE='file:///srv/acme-test/media')), 1)

    def test_s3_same_bucket_overlap(self):
        store = 's3://acme-test-bucket/themes'
        for q in ('s3://acme-test-bucket/themes', 's3://acme-test-bucket/themes/q', 's3://acme-test-bucket',
                  's3://acme-test-bucket/'):
            self.assertEqual(len(self.run_check(THEME_STORE=store, THEME_QUARANTINE=q)), 1, q)
        self.assertEqual(self.run_check(THEME_STORE=store, THEME_QUARANTINE='s3://acme-test-bucket/themes-q'), [])
        self.assertEqual(self.run_check(THEME_STORE=store, THEME_QUARANTINE='s3://acme-test-other/themes'), [])

    def test_default_settings_pass(self):
        from django.conf import settings
        self.assertEqual(check_quarantine_location(), [], settings.THEME_QUARANTINE)

    def test_unknown_scheme(self):
        self.assertEqual(len(self.run_check(THEME_QUARANTINE='ftp://acme-test.example.test/q')), 1)

    def test_nested_in_cache_dir(self):
        self.assertEqual(len(self.run_check(THEME_CACHE_DIR='/srv/acme-test/cache',
                                            THEME_QUARANTINE='file:///srv/acme-test/cache/q')), 1)

    def test_mixed_schemes_ok(self):
        self.assertEqual(self.run_check(THEME_STORE='s3://acme-test-bucket/t'), [])
