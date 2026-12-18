import datetime

from django.template import Context, Template
from django.utils import timezone

from apps.dashboard.banners.tests.utils import TenantTestCase, image_file, make_banner, make_slide


def render(slug='acme-test-banner'):
    return Template('{% load banner_tags %}{% render_banner "' + slug + '" %}').render(Context({}))


class RenderBannerTests(TenantTestCase):
    def setUp(self):
        super().setUp()
        self.banner = make_banner('ACME-TEST Banner')

    def test_missing_banner_or_no_live_slides_renders_nothing(self):
        self.assertEqual(render('acme-test-missing').strip(), '')
        make_slide(self.banner, is_visible=False)
        self.assertEqual(render().strip(), '')

    def test_renders_live_slides_in_order_with_escaped_text(self):
        hour = datetime.timedelta(hours=1)
        make_slide(self.banner, position=1, heading='ACME-TEST Second', subheading='<script>alert(1)</script>')
        make_slide(self.banner, position=0, heading='ACME-TEST First', button_text='Shop now',
                   link_type='url', link_url='/acme-test/sale/', color='#112233', text_color='#445566')
        make_slide(self.banner, position=2, heading='ACME-TEST Later', starts_at=timezone.now() + hour)
        html = render()
        self.assertLess(html.index('ACME-TEST First'), html.index('ACME-TEST Second'))
        self.assertNotIn('ACME-TEST Later', html)
        self.assertNotIn('<script>alert(1)</script>', html)
        self.assertIn('&lt;script&gt;alert(1)&lt;/script&gt;', html)
        self.assertIn('href="/acme-test/sale/"', html)
        self.assertIn('Shop now', html)
        self.assertIn('background-color: #112233', html)
        self.assertIn('color: #445566', html)

    def test_no_button_for_broken_link_and_mobile_source_when_set(self):
        slide = make_slide(self.banner, heading='ACME-TEST', button_text='Shop', link_type='url',
                           link_url='/acme-test/', alt_text='ACME-TEST alt')
        slide.link_url = 'javascript:alert(1)'  # bypasses form validation, as bad stored data would
        slide.mobile_image = image_file('m.png')
        slide.save()
        html = render()
        self.assertNotIn('javascript:', html)
        self.assertNotIn('Shop', html)
        self.assertIn('<source media="(max-width: 767.98px)"', html)
        self.assertIn('alt="ACME-TEST alt"', html)
