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


class HostTests(SimpleTestCase):
    def test_normalises(self):
        self.assertEqual(v.normalise_host(' Widget.Example.Test '), 'widget.example.test')
        self.assertEqual(v.normalise_host('*.example.test'), '*.example.test')
        self.assertEqual(v.normalise_host('bücher.example.test'), 'xn--bcher-kva.example.test')

    def test_rejects(self):
        for value in ('', 'localhost', '*.test', '*', '*.*.example.test', 'example.test:443', 'https://example.test',
                      '127.0.0.1', '[::1]', 'exa mple.test', '-bad.example.test', 'example.test/path',
                      'a' * 64 + '.example.test', None, 7):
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

    def test_rejects(self):
        for url in ('http://cdn.example.test/w.js', 'https://other.example.test/w.js', '//cdn.example.test/w.js',
                    'https://user:pw@cdn.example.test/w.js', 'https://cdn.example.test:8443/w.js',
                    'https://127.0.0.1/w.js', ' https://cdn.example.test/w.js', 'https://cdn.example.test/w.js\n',
                    'https://cdn.example.test\\@evil.test/w.js', 'javascript:alert(1)', 'data:text/javascript,1',
                    'https://cdn.example.test/' + 'a' * 2048, '', None):
            with self.subTest(url=url), self.assertRaises(ValidationError):
                v.validate_src_url(url, self.HOSTS)


class CodeTests(SimpleTestCase):
    def test_valid_is_returned_unchanged(self):
        code = "  window.acmeTest = 1;\n"
        self.assertEqual(v.validate_code(code), code)

    def test_rejects(self):
        for code in ('', '   ', '</script><img src=x onerror=alert(1)>', '</SCRIPT >', '<script>1</script>',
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
        for value in ('', ' ', 'a' * 101, 'a\nb', None):
            with self.subTest(value=value), self.assertRaises(ValidationError):
                v.validate_name(value)

    def test_banner_text(self):
        self.assertEqual(v.validate_banner_text('ACME-TEST cookies'), 'ACME-TEST cookies')
        for value in ('', 'a' * 501, None):
            with self.subTest(value=value), self.assertRaises(ValidationError):
                v.validate_banner_text(value)

    def test_privacy_url(self):
        for value in ('', '/privacy/', 'https://example.test/privacy'):
            with self.subTest(value=value):
                self.assertEqual(v.validate_privacy_url(value), value)
        for value in ('javascript:alert(1)', '//evil.test', 'http://example.test', '/a\\b', 'https://u@example.test',
                      'privacy', '/a b', None):
            with self.subTest(value=value), self.assertRaises(ValidationError):
                v.validate_privacy_url(value)
