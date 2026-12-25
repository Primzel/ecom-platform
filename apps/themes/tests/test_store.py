import os
import tempfile
import uuid
from urllib.parse import urlparse

from django.core.exceptions import ImproperlyConfigured
from django.test import SimpleTestCase

from apps.themes.errors import ManifestInvalid, VersionExists, VersionNotFound
from apps.themes.store import get_store
from apps.themes.store.filesystem import FileSystemStore
from apps.themes.store.s3 import S3Store


class StoreContract:
    """Behaviour every ThemeStore backend must have."""

    def make_store(self):
        raise NotImplementedError

    def setUp(self):
        self.store = self.make_store()

    def test_round_trip(self):
        self.store.put('acme-test-theme', '1.0.0', b'ACME-TEST zip', b'ACME-TEST sig')
        self.assertEqual(self.store.get('acme-test-theme', '1.0.0'), (b'ACME-TEST zip', b'ACME-TEST sig'))
        self.assertTrue(self.store.exists('acme-test-theme', '1.0.0'))
        self.assertFalse(self.store.exists('acme-test-theme', '2.0.0'))

    def test_versions_are_immutable(self):
        self.store.put('acme-test-theme', '1.0.0', b'a', b'b')
        with self.assertRaises(VersionExists):
            self.store.put('acme-test-theme', '1.0.0', b'c', b'd')
        self.assertEqual(self.store.get('acme-test-theme', '1.0.0'), (b'a', b'b'))

    def test_missing(self):
        with self.assertRaises(VersionNotFound):
            self.store.get('acme-test-theme', '9.9.9')

    def test_versions_sorted_by_semver(self):
        for version in ('1.10.0', '1.2.0', '1.2.0-dev.1', '1.2.0-dev.10', '1.2.0-dev.2'):
            self.store.put('acme-test-theme', version, b'a', b'b')
        self.assertEqual(self.store.versions('acme-test-theme'),
                         ['1.2.0-dev.1', '1.2.0-dev.2', '1.2.0-dev.10', '1.2.0', '1.10.0'])
        self.assertEqual(self.store.versions('acme-test-other'), [])

    def test_delete(self):
        self.store.put('acme-test-theme', '1.0.0', b'a', b'b')
        self.store.put('acme-test-theme', '1.1.0', b'c', b'd')
        self.store.delete('acme-test-theme', '1.0.0')
        self.assertFalse(self.store.exists('acme-test-theme', '1.0.0'))
        with self.assertRaises(VersionNotFound):
            self.store.get('acme-test-theme', '1.0.0')
        self.assertEqual(self.store.versions('acme-test-theme'), ['1.1.0'])
        self.store.delete('acme-test-theme', '1.0.0')  # missing is fine
        self.store.put('acme-test-theme', '1.0.0', b'e', b'f')  # the version can be written again
        self.assertEqual(self.store.get('acme-test-theme', '1.0.0'), (b'e', b'f'))
        with self.assertRaises(ManifestInvalid):
            self.store.delete('../etc', '1.0.0')

    def test_rejects_unsafe_names(self):
        for name, version in (('../etc', '1.0.0'), ('acme-test-theme', '../../x'), ('acme-test-theme', '1.0')):
            with self.subTest(name=name, version=version), self.assertRaises(ManifestInvalid):
                self.store.put(name, version, b'a', b'b')


class FileSystemStoreTests(StoreContract, SimpleTestCase):
    def make_store(self):
        return FileSystemStore(tempfile.mkdtemp(prefix='acme-test-store-'))


def localstack_endpoint():
    endpoint = os.getenv('AWS_S3_ENDPOINT_URL')
    if not endpoint:
        return None
    import socket
    parsed = urlparse(endpoint)
    try:
        socket.create_connection((parsed.hostname, parsed.port or 80), timeout=1).close()
    except OSError:
        return None
    return endpoint


class S3StoreTests(StoreContract, SimpleTestCase):
    """Runs against LocalStack in docker-compose; skipped when it is not reachable."""

    @classmethod
    def setUpClass(cls):
        super().setUpClass()
        cls.endpoint = localstack_endpoint()
        if not cls.endpoint:
            raise cls.skipTest(cls, 'LocalStack is not reachable')

    def make_store(self):
        bucket = f'acme-test-themes-{uuid.uuid4().hex[:12]}'
        store = S3Store(bucket, 'themes', self.endpoint)
        store.client.create_bucket(Bucket=bucket, CreateBucketConfiguration={
            'LocationConstraint': store.client.meta.region_name}
            if store.client.meta.region_name not in (None, 'us-east-1') else {})
        return store


class S3StoreDeleteTests(SimpleTestCase):
    """S3 delete without LocalStack: the signature goes first, so the version stops counting as published."""

    def test_delete_order_and_keys(self):
        from unittest import mock
        with mock.patch('apps.themes.store.s3.boto3') as boto3:
            store = S3Store('acme-test-bucket', 'themes')
            store.delete('acme-test-theme', '1.0.0')
        keys = [c.kwargs['Key'] for c in boto3.client.return_value.delete_object.call_args_list]
        self.assertEqual(keys, ['themes/acme-test-theme/1.0.0/package.zip.sig',
                                'themes/acme-test-theme/1.0.0/package.zip'])


class GetStoreTests(SimpleTestCase):
    def test_file(self):
        store = get_store('file:///tmp/acme-test-store')
        self.assertIsInstance(store, FileSystemStore)
        self.assertEqual(str(store.root), '/tmp/acme-test-store')

    def test_s3(self):
        store = get_store('s3://acme-test-bucket/some/prefix?endpoint=http://localstack.example.test:4566')
        self.assertEqual((store.bucket, store.prefix), ('acme-test-bucket', 'some/prefix'))
        self.assertEqual(store.client.meta.endpoint_url, 'http://localstack.example.test:4566')

    def test_rejects(self):
        for url in ('http://example.test/themes', 'ftp://example.test/x', 's3:///no-bucket', 'file://',
                    's3://acme-test-bucket?endpoint=file:///etc'):
            with self.subTest(url), self.assertRaises(ImproperlyConfigured):
                get_store(url)
