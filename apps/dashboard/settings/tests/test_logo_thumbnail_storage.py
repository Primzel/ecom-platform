"""The store logo renders as a thumbnail on both media storages: per-tenant file system and S3 (LocalStack).

The localhost_db theme used to pass setting.logo.url to {% oscar_thumbnail %}. On S3 that is a full http URL, which
sorl downloads, so it worked; on file system storage it is "/media/<tenant>/...", which the storage reads as a file
name outside its base directory and refuses (SuspiciousFileOperation), so no logo. Passing the field works on both.
"""
import shutil
import tempfile
import uuid
from pathlib import Path
from unittest import mock

from django.conf import settings
from django.db import connection
from django.template import engines
from django.test import override_settings
from django.utils.functional import empty
from sorl.thumbnail import default as sorl_default
from sorl.thumbnail.images import get_or_create_storage

# Not the banners/settings TenantTestCase: that one forces plain file system storage, and this test picks its own.
from apps.dashboard.banners.tests.utils import image_file
from apps.dashboard.configurable_menu.tests.utils import TenantTestCase
from apps.dashboard.settings.tests.utils import make_setting
from apps.themes.tests.test_store import localstack_endpoint

THEMES = Path(settings.BASE_DIR) / 'themes'
BRAND_TEMPLATES = (
    THEMES / 'localhost_db/templates/oscar/partials/brand.html',
    THEMES / 'eggs/templates/oscar/partials/brand.html',
)
# The favicon and dashboard/footer blocks use the same tag on the same field.
FAVICON = "{% load image_tags %}{% with image=setting.logo %}" \
          "{% oscar_thumbnail image '40x40' crop='center' quality=99 as thumb %}{{ thumb.url }}{% endwith %}"


def reset_storages():
    # sorl caches the storage it writes thumbnails to and memoizes the storage it reads cached thumbnails from; both
    # would carry one storage case into the next. Settings never change at run time, so this is a test-only concern.
    sorl_default.storage._wrapped = empty
    get_or_create_storage.cache_clear()


class LogoThumbnailContract:
    """Each storage case sets up STORAGES in setUp and says how to read a generated thumbnail back."""

    def thumbnail_exists(self, url):
        raise NotImplementedError

    def setUp(self):
        super().setUp()
        reset_storages()
        self.addCleanup(reset_storages)
        self.setting = make_setting(logo=False, logo_size='120x60')
        self.setting.logo.save('acme-test-logo.png', image_file(size=(300, 150)), save=True)

    def render(self, source):
        template = engines['django'].from_string(source)
        return template.render({'setting': self.setting, 'homepage_url': '/'})

    def assert_thumbnail(self, html):
        self.assertNotIn(self.setting.logo.url, html, 'the original image was served, not a thumbnail')
        urls = [part.split('"')[0] for part in html.split('src="')[1:]] or [html.strip()]
        self.assertTrue(urls and all(urls), 'no thumbnail URL rendered: {!r}'.format(html))
        for url in urls:
            self.assertIn('cache/', url)
            self.assertTrue(self.thumbnail_exists(url), 'thumbnail not stored: {}'.format(url))

    def test_brand_partials_render_a_stored_thumbnail(self):
        for path in BRAND_TEMPLATES:
            with self.subTest(path.relative_to(THEMES)):
                self.assert_thumbnail(self.render(path.read_text(encoding='utf-8')))

    def test_favicon_snippet_renders_a_stored_thumbnail(self):
        self.assert_thumbnail(self.render(FAVICON))


class FileSystemLogoThumbnailTests(LogoThumbnailContract, TenantTestCase):
    """Per-tenant file system storage, as on the single-server install."""

    def setUp(self):
        self.media_root = tempfile.mkdtemp(prefix='acme-test-media-')
        self.addCleanup(shutil.rmtree, self.media_root, ignore_errors=True)
        self.enterContext(override_settings(
            MEDIA_ROOT=self.media_root, MEDIA_URL='/media/',
            STORAGES={**settings.STORAGES,
                      'default': {'BACKEND': 'django_tenants.files.storage.TenantFileSystemStorage'}}))
        super().setUp()

    def thumbnail_exists(self, url):
        self.assertTrue(url.startswith('/media/'), url)
        return (Path(self.media_root) / url[len('/media/'):]).is_file()


class S3LogoThumbnailTests(LogoThumbnailContract, TenantTestCase):
    """The per-tenant S3 media storage, against LocalStack in docker-compose; skipped when it is not reachable."""

    def setUp(self):
        endpoint = localstack_endpoint()
        if not endpoint:
            self.skipTest('LocalStack is not reachable')
        from backends.storage_backends import MediaStorage
        self.bucket = 'acme-test-logo-{}'.format(uuid.uuid4().hex[:12])
        self.enterContext(override_settings(
            AWS_S3_ENDPOINT_URL=endpoint,
            STORAGES={**settings.STORAGES, 'default': {'BACKEND': 'backends.storage_backends.MediaStorage'}}))
        tenant = connection.tenant
        tenant.s3_bucket_name = self.bucket
        self.enterContext(mock.patch.dict(MediaStorage.tenants, {connection.schema_name: tenant}))
        self.storage = MediaStorage()
        client = self.storage.connection.meta.client
        region = client.meta.region_name
        client.create_bucket(Bucket=self.bucket, **(
            {'CreateBucketConfiguration': {'LocationConstraint': region}} if region not in (None, 'us-east-1') else {}))
        self.addCleanup(self._delete_bucket)
        super().setUp()

    def _delete_bucket(self):
        bucket = self.storage.connection.Bucket(self.bucket)
        bucket.objects.all().delete()
        bucket.delete()

    def thumbnail_exists(self, url):
        prefix = '/{}/'.format(self.bucket)
        self.assertIn(prefix, url)
        return self.storage.exists(url.split(prefix, 1)[1][len(self.storage.location) + 1:])
