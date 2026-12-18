import datetime
import time

from django.core.exceptions import ValidationError
from django.db import connection

from apps.dashboard.banners.models import banner_image_upload_to
from apps.dashboard.banners.tests.utils import (Slide, TenantTestCase, make_banner, make_category, make_slide)

NOW = datetime.datetime(2030, 6, 1, 12, 0)


class BannerTests(TenantTestCase):
    def test_slug_is_kept_when_renamed(self):
        banner = make_banner('ACME-TEST Home')
        self.assertEqual(banner.slug, 'acme-test-home')
        banner.title = 'ACME-TEST Renamed'
        banner.save()
        banner.refresh_from_db()
        self.assertEqual(banner.slug, 'acme-test-home')

    def test_touch_changes_version(self):
        banner = make_banner()
        before = banner.version
        time.sleep(0.001)
        banner.touch()
        banner.refresh_from_db()
        self.assertNotEqual(banner.version, before)

    def test_slides_are_ordered_by_position(self):
        banner = make_banner()
        second = make_slide(banner, position=1)
        first = make_slide(banner, position=0)
        self.assertEqual(list(banner.images.all()), [first, second])


class UploadPathTests(TenantTestCase):
    def test_random_name_in_schema_folder_keeps_only_image_extensions(self):
        path = banner_image_upload_to(None, 'Summer Sale.JPG')
        folder, name = path.rsplit('/', 1)
        self.assertEqual(folder, 'banners/{}'.format(connection.schema_name))
        self.assertTrue(name.endswith('.jpg'))
        self.assertEqual(len(name), 32 + len('.jpg'))
        self.assertNotIn('Summer', path)
        self.assertTrue(banner_image_upload_to(None, 'x.svg').rsplit('/', 1)[1].isalnum())


class SlideCleanTests(TenantTestCase):
    def setUp(self):
        super().setUp()
        self.banner = make_banner()

    def slide(self, **fields):
        return Slide(banner=self.banner, **fields)

    def test_no_button_needs_no_link(self):
        self.slide(heading='ACME-TEST').clean()

    def test_button_text_and_link_go_together(self):
        with self.assertRaises(ValidationError) as ctx:
            self.slide(button_text='Shop').clean()
        self.assertIn('link_type', ctx.exception.message_dict)
        with self.assertRaises(ValidationError) as ctx:
            self.slide(link_type='url', link_url='/acme-test/').clean()
        self.assertIn('button_text', ctx.exception.message_dict)
        self.slide(button_text='Shop', link_type='url', link_url='/acme-test/').clean()

    def test_link_target_is_required_for_its_type(self):
        with self.assertRaises(ValidationError) as ctx:
            self.slide(button_text='Shop', link_type='category').clean()
        self.assertIn('link_category', ctx.exception.message_dict)

    def test_end_must_be_after_start(self):
        for end in (NOW, NOW - datetime.timedelta(minutes=1)):
            with self.subTest(end=end), self.assertRaises(ValidationError) as ctx:
                self.slide(starts_at=NOW, ends_at=end).clean()
            self.assertIn('ends_at', ctx.exception.message_dict)
        self.slide(starts_at=NOW, ends_at=NOW + datetime.timedelta(minutes=1)).clean()

    def test_save_clears_targets_of_other_types(self):
        category = make_category()
        slide = make_slide(self.banner, button_text='Shop', link_type='category', link_category=category,
                           link_url='/stale/')
        self.assertEqual(slide.link_url, '')
        slide.link_type = ''
        slide.button_text = ''
        slide.save()
        self.assertIsNone(slide.link_category)
        self.assertIsNone(slide.get_link_url())


class SlideStatusTests(TenantTestCase):
    def setUp(self):
        super().setUp()
        self.banner = make_banner()

    def test_status_order_and_boundaries(self):
        hour = datetime.timedelta(hours=1)
        cases = [
            (dict(image=False), Slide.STATUS_NO_IMAGE),
            (dict(image=False, is_visible=False), Slide.STATUS_NO_IMAGE),
            (dict(is_visible=False), Slide.STATUS_HIDDEN),
            (dict(starts_at=NOW + hour), Slide.STATUS_SCHEDULED),
            (dict(ends_at=NOW), Slide.STATUS_ENDED),
            (dict(starts_at=NOW, ends_at=NOW + hour), Slide.STATUS_LIVE),
            (dict(), Slide.STATUS_LIVE),
        ]
        for fields, expected in cases:
            with self.subTest(fields=fields):
                slide = make_slide(self.banner, **fields)
                self.assertEqual(slide.status(NOW), expected)
                self.assertEqual(slide.is_live(NOW), expected == Slide.STATUS_LIVE)
