"""Footer content rules and the FooterSettings row. All data is obviously fake (ACME-TEST, example.test)."""
from django.core.exceptions import ValidationError
from django.db import IntegrityError, transaction
from django.test import SimpleTestCase

from apps.dashboard.settings import footer
from apps.dashboard.settings.models import FooterSettings
from apps.dashboard.settings.tests.utils import TenantTestCase


def box(**fields):
    return dict({'icon': 'delivery', 'title': 'ACME-TEST Delivery', 'text': 'ACME-TEST text'}, **fields)


class FeatureRulesTests(SimpleTestCase):
    def test_valid_boxes_are_stripped(self):
        self.assertEqual(footer.clean_features([box(title='  ACME-TEST Delivery  ', text='')]), [box(text='')])
        self.assertEqual(footer.clean_features([]), [])

    def test_invalid_boxes_are_refused(self):
        cases = {
            'not a list': {'icon': 'delivery'},
            'too many': [box()] * 5,
            'icon outside the list': [box(icon='rocket fa-spin')],
            'unknown key': [dict(box(), color='red')],
            'missing key': [{'icon': 'delivery', 'title': 'ACME-TEST'}],
            'empty title': [box(title='   ')],
            'long title': [box(title='A' * 61)],
            'long text': [box(text='A' * 121)],
            'title not text': [box(title=5)],
            'two lines': [box(title='ACME-TEST\nsecond line')],
        }
        for name, value in cases.items():
            with self.subTest(name):
                with self.assertRaises(ValidationError):
                    footer.clean_features(value)


class SocialRulesTests(SimpleTestCase):
    def test_keeps_set_links_and_drops_empty_ones(self):
        self.assertEqual(
            footer.clean_social_links({'x': 'https://example.test/acme-test', 'facebook': '', 'youtube': None}),
            {'x': 'https://example.test/acme-test'})

    def test_only_https_links_with_a_host(self):
        for url in ['http://example.test/', 'javascript:alert(1)', 'https://', '//example.test/',
                    'https://user:secret@example.test/', ' https://example.test/', 'https://example.test/\x00',
                    'https://exa mple.test/', 'https://[::1', 'https://example.test/' + 'a' * 500, 5]:
            with self.subTest(url=url):
                with self.assertRaises(ValidationError):
                    footer.clean_social_links({'facebook': url})

    def test_unknown_networks_and_non_objects_are_refused(self):
        for value in [{'tiktok': 'https://example.test/'}, ['https://example.test/']]:
            with self.subTest(value=value):
                with self.assertRaises(ValidationError):
                    footer.clean_social_links(value)


class CopyrightRulesTests(SimpleTestCase):
    def test_copyright_is_one_stripped_line(self):
        self.assertEqual(footer.clean_copyright('  ACME-TEST ©  '), 'ACME-TEST ©')
        for value in ['A' * 201, 'ACME-TEST\nline', None]:
            with self.subTest(value=value):
                with self.assertRaises(ValidationError):
                    footer.clean_copyright(value)


class FooterSettingsModelTests(TenantTestCase):
    def test_defaults_and_a_single_row(self):
        self.assertIsNone(FooterSettings.current())
        row = FooterSettings.objects.create(pk=FooterSettings.SINGLETON_PK)
        self.assertEqual(
            (row.show_account_links, row.features, row.social_links, row.show_contact, row.show_payment_methods,
             row.copyright_text),
            (True, [], {}, False, True, ''))
        self.assertEqual(FooterSettings.current(), row)
        self.assertEqual(row.version, row.updated_at.isoformat())
        with self.assertRaises(IntegrityError), transaction.atomic():
            FooterSettings.objects.create(pk=2)
