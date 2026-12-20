from django.core.exceptions import ValidationError
from django.test import SimpleTestCase

from apps.dashboard.integrations import catalog, validators as v


class ProviderConfigTests(SimpleTestCase):
    def setUp(self):
        self.ga4 = catalog.get('ga4')

    def test_valid(self):
        self.assertEqual(v.validate_provider_config(self.ga4, {'measurement_id': 'G-TEST0001'}),
                         {'measurement_id': 'G-TEST0001'})

    def test_bad_value_is_keyed_by_field(self):
        with self.assertRaises(ValidationError) as caught:
            v.validate_provider_config(self.ga4, {'measurement_id': "G-1');alert(1)//"})
        self.assertIn('measurement_id', caught.exception.message_dict)

    def test_extra_or_missing_keys_or_non_dict(self):
        for config in ({}, {'measurement_id': 'G-TEST0001', 'extra': 'x'}, ['G-TEST0001'], None,
                       {'measurement_id': 12345}):
            with self.subTest(config=config), self.assertRaises(ValidationError):
                v.validate_provider_config(self.ga4, config)

    def test_non_string_keys_raise_validation_error(self):
        with self.assertRaises(ValidationError):
            v.validate_provider_config(self.ga4, {1: 'a', 'b': 'c'})


class HostTests(SimpleTestCase):
    def test_normalises(self):
        self.assertEqual(v.normalise_host(' Widget.Example.Test '), 'widget.example.test')
        self.assertEqual(v.normalise_host('*.example.test'), '*.example.test')
        self.assertEqual(v.normalise_host('xn--bcher-kva.example.test'), 'xn--bcher-kva.example.test')
        self.assertEqual(v.normalise_host('123.example.test'), '123.example.test')

    def test_rejects(self):
        for value in ('', 'localhost', '*.test', '*', '*.*.example.test', 'example.test:443', 'https://example.test',
                      '127.0.0.1', '[::1]', 'exa mple.test', '-bad.example.test', 'example.test/path',
                      'a' * 64 + '.example.test', None, 7,
                      '0x7f.1', '0x7f.0.0.1', '127.0.0.0x1', '1.2.3.0x4',
                      'bücher.example.test', 'faß.example.test', 'cdn\u200b.example.test',
                      'cdn。example。test', 'cdn.example.test\xa0x'):
            with self.subTest(value=value), self.assertRaises(ValidationError):
                v.normalise_host(value)

    def test_list_rules(self):
        self.assertEqual(v.validate_hosts([], required=False), [])
        self.assertEqual(v.validate_hosts(['a.example.test', 'A.example.test'], required=True), ['a.example.test'])
        with self.assertRaises(ValidationError):
            v.validate_hosts([], required=True)
        with self.assertRaises(ValidationError):
            v.validate_hosts(['h{}.example.test'.format(i) for i in range(11)], required=False)
        with self.assertRaises(ValidationError):
            v.validate_hosts('a.example.test', required=False)

    def test_trailing_nbsp_rejected(self):
        with self.assertRaises(ValidationError):
            v.normalise_host('cdn.example.test\xa0')

    def test_oversized_raw_list_rejected_before_normalising(self):
        with self.assertRaises(ValidationError):
            v.validate_hosts([None] * (10 * 5 + 1), required=False)

    def test_host_allowed(self):
        self.assertTrue(v.host_allowed('cdn.example.test', ['cdn.example.test']))
        self.assertTrue(v.host_allowed('a.cdn.example.test', ['*.cdn.example.test']))
        self.assertFalse(v.host_allowed('cdn.example.test', ['*.cdn.example.test']))
        self.assertFalse(v.host_allowed('evilcdn.example.test', ['*.cdn.example.test']))
        self.assertFalse(v.host_allowed('cdn.example.test.evil.test', ['cdn.example.test']))


class SrcUrlTests(SimpleTestCase):
    HOSTS = ['cdn.example.test']

    def test_valid(self):
        url = 'https://cdn.example.test/widget.js?v=1'
        self.assertEqual(v.validate_src_url(url, self.HOSTS), url)
        self.assertEqual(v.validate_src_url('https://cdn.example.test:443/w.js', self.HOSTS),
                         'https://cdn.example.test:443/w.js')

    def test_query_with_escapes_accepted(self):
        url = 'https://cdn.example.test/w.js?v=1&x=%20'
        self.assertEqual(v.validate_src_url(url, self.HOSTS), url)

    def test_wildcard_host_in_url_rejected(self):
        with self.assertRaises(ValidationError):
            v.validate_src_url('https://*.example.test/w.js', ['*.example.test'])

    def test_ip_literal_rejected_even_if_listed(self):
        with self.assertRaises(ValidationError):
            v.validate_src_url('https://0x7f.1/w.js', ['0x7f.1'])

    def test_rejects(self):
        for url in ('http://cdn.example.test/w.js', 'https://other.example.test/w.js', '//cdn.example.test/w.js',
                    'https://user:pw@cdn.example.test/w.js', 'https://cdn.example.test:8443/w.js',
                    'https://127.0.0.1/w.js', ' https://cdn.example.test/w.js', 'https://cdn.example.test/w.js\n',
                    'https://cdn.example.test\\@evil.test/w.js', 'javascript:alert(1)', 'data:text/javascript,1',
                    'https://cdn.example.test/' + 'a' * 2048, '', None,
                    'https://0x7f.1/w.js', 'https://0x7f.0.0.1/w.js', 'https://127.0.0.0x1/w.js',
                    'https://1.2.3.0x4/w.js', 'https://faß.example.test/w.js',
                    'https://cdn\u200b.example.test/w.js', 'https://cdn。example。test/w.js',
                    'https://cdn.example.test\xa0/w.js',
                    'https://cdn.example.test/w.js?"><script>alert(1)</script>',
                    'https://cdn.example.test/w.js?a=\'b', 'https://[cdn.example.test]/w.js'):
            with self.subTest(url=url), self.assertRaises(ValidationError):
                v.validate_src_url(url, self.HOSTS)


class CodeTests(SimpleTestCase):
    def test_valid_is_returned_unchanged(self):
        code = "  window.acmeTest = 1;\n"
        self.assertEqual(v.validate_code(code), code)

    def test_rejects(self):
        for code in ('\ud800x', '', '   ', '</script><img src=x onerror=alert(1)>', '</SCRIPT >', '<script>1</script>',
                     '<!-- x', 'a\x00b', 'x' * (20 * 1024 + 1), None):
            with self.subTest(code=(code or '')[:20]), self.assertRaises(ValidationError):
                v.validate_code(code)

    def test_limit_counts_bytes(self):
        v.validate_code('x' * (20 * 1024))
        with self.assertRaises(ValidationError):
            v.validate_code('é' * (10 * 1024 + 1))  # 2 bytes each


class TextTests(SimpleTestCase):
    def test_name(self):
        self.assertEqual(v.validate_name('  ACME-TEST  '), 'ACME-TEST')
        for value in ('', ' ', 'a' * 101, 'a\nb', None, 'ACME\u202eTEST', 'a\ud800', 'a\u200bb', 'a\u2028b', 'a\ufeffb'):
            with self.subTest(value=value), self.assertRaises(ValidationError):
                v.validate_name(value)

    def test_banner_text(self):
        self.assertEqual(v.validate_banner_text('ACME-TEST cookies'), 'ACME-TEST cookies')
        for value in ('', 'a' * 501, None, 'a\x00b', 'a\x07b', 'a\ud800'):
            with self.subTest(value=value), self.assertRaises(ValidationError):
                v.validate_banner_text(value)
        self.assertEqual(v.validate_banner_text('line1\nline2'), 'line1\nline2')

    def test_privacy_url(self):
        for value in ('', '/privacy/', 'https://example.test/privacy'):
            with self.subTest(value=value):
                self.assertEqual(v.validate_privacy_url(value), value)
        for value in ('javascript:alert(1)', '//evil.test', 'http://example.test', '/a\\b', 'https://u@example.test',
                      'privacy', '/a b', None, '/privacy"onmouseover=alert(1)', '/p<svg/onload=alert(1)>',
                      'https://example.test/p"x', 'https://[x]/'):
            with self.subTest(value=value), self.assertRaises(ValidationError):
                v.validate_privacy_url(value)
