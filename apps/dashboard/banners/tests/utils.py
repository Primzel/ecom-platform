"""Factories for banner tests. All data is obviously fake (ACME-TEST)."""
import shutil
import tempfile
from io import BytesIO

from django.core.files.uploadedfile import SimpleUploadedFile
from django.test import override_settings
from oscar.core.loading import get_model
from PIL import Image

from apps.dashboard.configurable_menu.tests.utils import TenantTestCase as BaseTenantTestCase
from apps.dashboard.configurable_menu.tests.utils import make_category, make_page, make_product, make_user  # noqa: F401

Banner = get_model('banners', 'Banner')
Slide = get_model('banners', 'BannerImage')

CONTENT_TYPES = {'PNG': 'image/png', 'JPEG': 'image/jpeg', 'WEBP': 'image/webp', 'GIF': 'image/gif'}


class TenantTestCase(BaseTenantTestCase):
    """Uses a temporary media folder and local storages, so tests never write to S3."""

    def setUp(self):
        super().setUp()
        media_root = tempfile.mkdtemp(prefix='acme-test-media-')
        self.addCleanup(shutil.rmtree, media_root, ignore_errors=True)
        storages = override_settings(MEDIA_ROOT=media_root, STORAGES={
            'default': {'BACKEND': 'django.core.files.storage.FileSystemStorage'},
            'staticfiles': {'BACKEND': 'django.contrib.staticfiles.storage.StaticFilesStorage'},
        })
        storages.enable()
        self.addCleanup(storages.disable)


def image_file(name='acme-test.png', fmt='PNG', size=(4, 4)):
    buffer = BytesIO()
    Image.new('RGB', size, (200, 10, 10)).save(buffer, fmt)
    return SimpleUploadedFile(name, buffer.getvalue(), content_type=CONTENT_TYPES[fmt])


def make_banner(title='ACME-TEST Banner'):
    return Banner.objects.create(title=title)


def make_slide(banner, image=True, **fields):
    fields.setdefault('position', banner.images.count())
    slide = Slide(banner=banner, **fields)
    if image:
        slide.image = image_file()
    slide.save()
    return slide
