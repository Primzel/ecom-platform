import datetime
import time

from django.contrib.auth.models import AnonymousUser
from django.core.exceptions import PermissionDenied
from django.core.files.uploadedfile import SimpleUploadedFile
from django.db import connection

from apps.dashboard.banners import services
from apps.dashboard.banners.tests.utils import (Banner, Slide, TenantTestCase, image_file, make_banner, make_category,
                                                make_slide, make_user)

NOW = datetime.datetime(2030, 6, 1, 12, 0)


def slide_data(**overrides):
    data = {'heading': 'ACME-TEST Heading', 'subheading': 'ACME-TEST Sub', 'button_text': 'Shop',
            'alt_text': 'ACME-TEST alt', 'link_type': 'url', 'link_category': None, 'link_product': None,
            'link_page': None, 'link_url': '/acme-test/', 'color': '#FFFFFF', 'text_color': '#222222',
            'is_visible': True, 'starts_at': None, 'ends_at': None}
    data.update(overrides)
    return data


class ServiceTestCase(TenantTestCase):
    def setUp(self):
        super().setUp()
        self.user = make_user('acme-test-staff', staff=True)
        self.banner = make_banner()

    def version(self):
        self.banner.refresh_from_db()
        return self.banner.version


class StaffOnlyServiceTests(ServiceTestCase):
    """Defence in depth: the service layer denies everyone but active staff, whatever the view did."""

    def mutations(self, user):
        slide = make_slide(self.banner)
        version = self.version()
        return {
            'create_banner': lambda: services.create_banner({'title': 'ACME-TEST New'}, user),
            'rename_banner': lambda: services.rename_banner(self.banner.pk, {'title': 'ACME-TEST X'}, user),
            'delete_banner': lambda: services.delete_banner(self.banner.pk, user),
            'create_slide': lambda: services.create_slide(self.banner.pk, version, user),
            'update_slide': lambda: services.update_slide(self.banner.pk, slide.pk, version, slide_data(), user),
            'reorder_slides': lambda: services.reorder_slides(self.banner.pk, version, [slide.pk], user),
            'delete_slide': lambda: services.delete_slide(self.banner.pk, slide.pk, version, user),
            'set_slide_image': lambda: services.set_slide_image(self.banner.pk, slide.pk, version, 'desktop', None,
                                                                user),
        }

    def assert_all_denied(self, user):
        for name, call in self.mutations(user).items():
            with self.subTest(mutation=name), self.assertRaises(PermissionDenied):
                call()
        self.assertEqual(Banner.objects.count(), 1)
        self.assertEqual(Slide.objects.count(), 1)

    def test_non_staff_user_is_denied(self):
        self.assert_all_denied(make_user('acme-test-customer', staff=False))

    def test_anonymous_user_is_denied(self):
        self.assert_all_denied(AnonymousUser())

    def test_none_user_is_denied(self):
        self.assert_all_denied(None)

    def test_inactive_staff_user_is_denied(self):
        user = make_user('acme-test-inactive', staff=True)
        user.is_active = False
        user.save()
        self.assert_all_denied(user)


class BannerServiceTests(ServiceTestCase):
    def test_create_rename_delete(self):
        banner = services.create_banner({'title': 'ACME-TEST New'}, self.user)
        self.assertEqual(banner.slug, 'acme-test-new')
        services.rename_banner(banner.pk, {'title': 'ACME-TEST Renamed'}, self.user)
        banner.refresh_from_db()
        self.assertEqual((banner.title, banner.slug), ('ACME-TEST Renamed', 'acme-test-new'))
        make_slide(banner)
        make_slide(banner)
        self.assertEqual(services.delete_banner(banner.pk, self.user), 2)
        self.assertFalse(Banner.objects.filter(pk=banner.pk).exists())

    def test_title_is_required(self):
        with self.assertRaises(services.InvalidData) as ctx:
            services.create_banner({'title': ''}, self.user)
        self.assertIn('title', ctx.exception.errors)

    def test_audit_lines_hold_ids_only(self):
        with self.assertLogs('primzel.audit', 'INFO') as logs:
            services.rename_banner(self.banner.pk, {'title': 'ACME-TEST Secret Title'}, self.user)
        line = logs.output[0]
        self.assertIn('action=banner_renamed banner_id={} slide_id=- user_id={} schema={}'.format(
            self.banner.pk, self.user.pk, connection.schema_name), line)
        self.assertNotIn('Secret', line)


class SlideServiceTests(ServiceTestCase):
    def test_create_slide_is_hidden_and_last_and_bumps_version(self):
        make_slide(self.banner)
        before = self.version()
        time.sleep(0.001)
        slide = services.create_slide(self.banner.pk, before, self.user)
        self.assertEqual((slide.position, slide.is_visible), (1, False))
        self.assertNotEqual(self.version(), before)

    def test_stale_or_missing_version_is_rejected(self):
        for version in (None, '2000-01-01T00:00:00'):
            with self.subTest(version=version), self.assertRaises(services.StaleBannerError):
                services.create_slide(self.banner.pk, version, self.user)

    def test_update_slide_and_validation(self):
        slide = make_slide(self.banner)
        services.update_slide(self.banner.pk, slide.pk, self.version(), slide_data(), self.user)
        slide.refresh_from_db()
        self.assertEqual((slide.heading, slide.link_url), ('ACME-TEST Heading', '/acme-test/'))
        for bad, field in ((slide_data(link_url='javascript:alert(1)'), 'link_url'),
                           (slide_data(button_text=''), 'button_text'),
                           (slide_data(starts_at='2030-01-02T10:00', ends_at='2030-01-01T10:00'), 'ends_at'),
                           (slide_data(color='red;background:url(x)'), 'color')):
            with self.subTest(field=field), self.assertRaises(services.InvalidData) as ctx:
                services.update_slide(self.banner.pk, slide.pk, self.version(), bad, self.user)
            self.assertIn(field, ctx.exception.errors)

    def test_slides_of_another_banner_are_not_found(self):
        other = make_slide(make_banner('ACME-TEST Other'))
        with self.assertRaises(Slide.DoesNotExist):
            services.update_slide(self.banner.pk, other.pk, self.version(), slide_data(), self.user)
        with self.assertRaises(Slide.DoesNotExist):
            services.delete_slide(self.banner.pk, other.pk, self.version(), self.user)

    def test_reorder_needs_exactly_this_banners_slides(self):
        a, b, c = make_slide(self.banner), make_slide(self.banner), make_slide(self.banner)
        foreign = make_slide(make_banner('ACME-TEST Other'))
        services.reorder_slides(self.banner.pk, self.version(), [c.pk, a.pk, b.pk], self.user)
        self.assertEqual(list(self.banner.images.values_list('pk', flat=True)), [c.pk, a.pk, b.pk])
        for order in ([a.pk, b.pk], [a.pk, b.pk, c.pk, foreign.pk], [a.pk, a.pk, b.pk], [a.pk, b.pk, foreign.pk],
                      'nope', [a.pk, b.pk, True]):
            with self.subTest(order=order), self.assertRaises(services.ActionError):
                services.reorder_slides(self.banner.pk, self.version(), order, self.user)

    def test_delete_slide(self):
        slide = make_slide(self.banner)
        services.delete_slide(self.banner.pk, slide.pk, self.version(), self.user)
        self.assertFalse(Slide.objects.filter(pk=slide.pk).exists())


class SlideImageTests(ServiceTestCase):
    def setUp(self):
        super().setUp()
        self.slide = make_slide(self.banner, image=False)

    def upload(self, kind, image):
        return services.set_slide_image(self.banner.pk, self.slide.pk, self.version(), kind, image, self.user)

    def test_upload_each_format_then_remove(self):
        for fmt, ext in (('PNG', '.png'), ('JPEG', '.jpg'), ('WEBP', '.webp')):
            with self.subTest(fmt=fmt):
                slide = self.upload('desktop', image_file('ACME-TEST photo' + ext, fmt))
                self.assertTrue(slide.image.name.startswith('banners/{}/'.format(connection.schema_name)))
                self.assertTrue(slide.image.name.endswith(ext))
                self.assertNotIn('photo', slide.image.name)
        self.upload('mobile', image_file())
        slide = self.upload('desktop', None)
        self.assertFalse(slide.image)
        self.assertTrue(slide.mobile_image)

    def test_rejects_bad_files_and_kinds(self):
        bad = [
            ('desktop', SimpleUploadedFile('x.png', b'not an image', content_type='image/png'), 'image'),
            ('desktop', SimpleUploadedFile('x.svg', b'<svg xmlns="http://www.w3.org/2000/svg"/>',
                                           content_type='image/svg+xml'), 'image'),
            ('desktop', image_file('x.gif', 'GIF'), 'image'),
            ('banner', image_file(), 'kind'),
        ]
        for kind, upload, field in bad:
            with self.subTest(name=upload.name, kind=kind), self.assertRaises(services.InvalidData) as ctx:
                self.upload(kind, upload)
            self.assertIn(field, ctx.exception.errors)

    def test_rejects_files_over_5_mb(self):
        upload = image_file()
        upload.size = services.MAX_IMAGE_BYTES + 1
        with self.assertRaises(services.InvalidData):
            self.upload('desktop', upload)


class ReadTests(ServiceTestCase):
    def test_serialize_banner(self):
        category = make_category()
        slide = make_slide(self.banner, heading='ACME-TEST', button_text='Shop', link_type='category',
                           link_category=category, starts_at=NOW + datetime.timedelta(days=1))
        data = services.serialize_banner(self.banner, NOW)
        self.assertEqual(data['version'], self.banner.version)
        node = data['slides'][0]
        self.assertEqual((node['id'], node['status'], node['target_id'], node['broken']),
                         (slide.pk, 'scheduled', category.pk, False))
        self.assertEqual(node['starts_at'], '2030-06-02T12:00:00')
        category.delete()
        self.assertTrue(services.serialize_banner(self.banner, NOW)['slides'][0]['broken'])

    def test_live_slides_filters_orders_and_sanitises(self):
        hour = datetime.timedelta(hours=1)
        second = make_slide(self.banner, position=2, heading='ACME-TEST Second')
        make_slide(self.banner, position=1, is_visible=False)
        make_slide(self.banner, position=0, image=False)
        make_slide(self.banner, position=3, ends_at=NOW)
        first = make_slide(self.banner, position=1, heading='ACME-TEST First', starts_at=NOW - hour,
                           button_text='Shop', link_type='url', link_url='/acme-test/')
        Slide.objects.filter(pk=second.pk).update(color='red;x', text_color='')
        slides = services.live_slides(self.banner, NOW)
        self.assertEqual([s['heading'] for s in slides], ['ACME-TEST First', 'ACME-TEST Second'])
        self.assertEqual(slides[0]['url'], '/acme-test/')
        self.assertIsNone(slides[1]['url'])
        self.assertEqual((slides[1]['color'], slides[1]['text_color']), ('#FFFFFF', '#222222'))
        self.assertEqual(slides[1]['alt'], 'ACME-TEST Second')
        self.assertEqual(first.pk, Slide.objects.get(heading='ACME-TEST First').pk)

    def test_banner_summaries(self):
        make_slide(self.banner)
        make_slide(self.banner, is_visible=False)
        home = make_banner('Main Banner')
        summaries = {s['banner'].pk: s for s in services.banner_summaries(NOW)}
        mine = summaries[self.banner.pk]
        self.assertEqual((mine['slide_count'], mine['live_count'], mine['placement']), (2, 1, None))
        self.assertTrue(mine['thumbnail_url'])
        self.assertEqual(str(summaries[home.pk]['placement']), 'Home page')
        self.assertIsNone(summaries[home.pk]['thumbnail_url'])
