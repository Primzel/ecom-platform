import importlib

from django.apps import apps as django_apps
from django.test import SimpleTestCase

from apps.dashboard.banners.legacy import convert_legacy_html
from apps.dashboard.banners.tests.utils import Slide, TenantTestCase, make_banner


class ConvertLegacyHtmlTests(SimpleTestCase):
    def test_heading_body_and_button(self):
        html = ('<h2 class="x">Summer <b>Sale</b></h2><p>Up to 50%&nbsp;off</p>'
                '<p>Ends soon</p><a class="btn" href="/acme-test/sale/">Shop now</a>')
        self.assertEqual(convert_legacy_html(html), {
            'heading': 'Summer Sale', 'subheading': 'Up to 50% off Ends soon',
            'button_text': 'Shop now', 'link_url': '/acme-test/sale/'})

    def test_unsafe_links_scripts_and_styles_are_dropped(self):
        html = '<script>alert(1)</script><style>p{}</style><a href="javascript:alert(1)">Click</a>'
        self.assertEqual(convert_legacy_html(html), {
            'heading': '', 'subheading': 'Click', 'button_text': '', 'link_url': ''})

    def test_link_without_text_is_not_a_button(self):
        result = convert_legacy_html('<a href="/acme-test/"><img src="/x.png"></a><p>Text</p>')
        self.assertEqual((result['button_text'], result['link_url'], result['subheading']), ('', '', 'Text'))

    def test_overlong_link_is_not_a_button(self):
        result = convert_legacy_html('<a href="/acme-test/' + 'x' * 600 + '">Go</a>')
        self.assertEqual((result['link_url'], result['button_text'], result['subheading']), ('', '', 'Go'))

    def test_lengths_are_capped_and_empty_input_is_fine(self):
        result = convert_legacy_html('<h1>{}</h1><p>{}</p>'.format('H' * 300, 'B' * 300))
        self.assertEqual((len(result['heading']), len(result['subheading'])), (120, 255))
        self.assertEqual(convert_legacy_html(''), {'heading': '', 'subheading': '', 'button_text': '', 'link_url': ''})
        self.assertEqual(convert_legacy_html(None)['heading'], '')


class DataMigrationTests(TenantTestCase):
    def test_forwards_converts_slides_and_numbers_positions(self):
        migration = importlib.import_module('apps.dashboard.banners.migrations.0006_slide_content_data')
        banner = make_banner('ACME-TEST Home')
        first = Slide.objects.create(banner=banner, image='banners/x/a.png', position=9,
                                     legacy_content='<h1>Hello</h1><a href="https://example.test/">Go</a>')
        second = Slide.objects.create(banner=banner, image='banners/x/b.png', position=3, is_visible=False,
                                      legacy_content='<p>Plain</p>')

        migration.forwards(django_apps, None)

        first.refresh_from_db()
        second.refresh_from_db()
        self.assertEqual((first.position, second.position), (0, 1))
        self.assertEqual((first.heading, first.button_text, first.link_type, first.link_url),
                         ('Hello', 'Go', 'url', 'https://example.test/'))
        self.assertEqual((second.subheading, second.link_type, second.button_text), ('Plain', '', ''))
        self.assertEqual(first.alt_text, 'ACME-TEST Home')
        self.assertTrue(second.is_visible)
        self.assertIn('<h1>Hello</h1>', first.legacy_content)
