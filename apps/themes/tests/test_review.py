import json
import time

from django.test import SimpleTestCase

from apps.themes.review import MAX_FILE_LINES, MAX_TOTAL_LINES, build_report
from apps.themes.scan import ScanResult
from apps.themes.store_validate import LintError

CLEAN = ScanResult(clean=True, signature=None)


class ReportTests(SimpleTestCase):
    def test_added_changed_removed_unchanged(self):
        previous = {'templates/a.html': b'one\ntwo\n', 'templates/b.html': b'gone\n', 'static/same.css': b'x'}
        new = {'templates/a.html': b'one\nthree\n', 'templates/c.html': b'new\n', 'static/same.css': b'x'}
        report = build_report(new, previous, [], CLEAN)
        self.assertEqual(report['added'], ['templates/c.html'])
        self.assertEqual(report['changed'], ['templates/a.html'])
        self.assertEqual(report['removed'], ['templates/b.html'])
        self.assertEqual(report['unchanged_count'], 1)
        self.assertFalse(report['truncated'])
        diff = report['diffs']['templates/a.html']
        self.assertIn('-two', diff)
        self.assertIn('+three', diff)
        self.assertIn('+new', report['diffs']['templates/c.html'])
        self.assertIn('-gone', report['diffs']['templates/b.html'])
        self.assertNotIn('static/same.css', report['diffs'])

    def test_no_previous_means_all_added(self):
        report = build_report({'templates/a.html': b'x\n'}, None, [], CLEAN)
        self.assertEqual(report['added'], ['templates/a.html'])
        self.assertEqual(report['changed'], [])

    def test_binaries_by_hash_only(self):
        blob = b'\x89PNG ACME-TEST-SECRET-BYTES'
        report = build_report({'static/logo.png': blob, 'static/o.png': b'1'}, {'static/o.png': b'2'}, [], CLEAN)
        by_path = {b['path']: b for b in report['binaries']}
        self.assertEqual(by_path['static/logo.png']['size'], len(blob))
        self.assertEqual(len(by_path['static/logo.png']['sha256']), 64)
        self.assertEqual(by_path['static/logo.png']['status'], 'added')
        self.assertEqual(by_path['static/o.png']['status'], 'changed')
        self.assertEqual(report['diffs'], {})
        self.assertNotIn('ACME-TEST-SECRET', json.dumps(report))

    def test_removed_binary(self):
        report = build_report({}, {'static/x.png': b'abc'}, [], CLEAN)
        self.assertEqual(report['binaries'][0]['status'], 'removed')

    def test_per_file_truncation(self):
        big = ''.join(f'line {i}\n' for i in range(MAX_FILE_LINES + 500)).encode()
        report = build_report({'templates/big.html': big}, None, [], CLEAN)
        self.assertTrue(report['truncated'])
        self.assertEqual(len(report['diffs']['templates/big.html']), MAX_FILE_LINES)

    def test_total_truncation(self):
        chunk = ''.join(f'l{i}\n' for i in range(MAX_FILE_LINES)).encode()
        files = {f'templates/f{i}.html': chunk for i in range(12)}
        report = build_report(files, None, [], CLEAN)
        self.assertTrue(report['truncated'])
        self.assertLessEqual(sum(len(v) for v in report['diffs'].values()), MAX_TOTAL_LINES)

    def test_invalid_utf8_replaced(self):
        report = build_report({'templates/a.html': b'caf\xe9\n'}, None, [], CLEAN)
        self.assertIn('+caf\ufffd', report['diffs']['templates/a.html'])

    def test_json_serialisable_with_lint_and_scan(self):
        lint = [LintError(path='templates/a.html', line=3, rule='acme-test-rule', message='ACME-TEST message')]
        report = build_report({'templates/a.html': b'x\n'}, None, lint, ScanResult(clean=False, signature='Acme.Test'))
        json.dumps(report)
        self.assertEqual(report['lint'], [{'path': 'templates/a.html', 'line': 3, 'rule': 'acme-test-rule',
                                           'message': 'ACME-TEST message'}])
        self.assertEqual(report['scan'], {'clean': False, 'signature': 'Acme.Test'})


class HardeningTests(SimpleTestCase):
    def test_huge_files_skip_difflib(self):
        old = ''.join(f'old {i}\n' for i in range(20000)).encode()
        new = ''.join(f'new {i}\n' for i in range(20000)).encode()
        start = time.monotonic()
        report = build_report({'templates/big.html': new}, {'templates/big.html': old}, [], CLEAN)
        self.assertLess(time.monotonic() - start, 2)
        self.assertTrue(report['truncated'])
        lines = report['diffs']['templates/big.html']
        self.assertEqual(len(lines), 1)
        self.assertTrue(lines[0].startswith('[diff skipped: file too large'))
        self.assertIn(hashlib_sha(old), lines[0])
        self.assertIn(hashlib_sha(new), lines[0])

    def test_large_bytes_skip(self):
        data = b'x' * (512 * 1024 + 1)
        report = build_report({'templates/a.html': data}, None, [], CLEAN)
        self.assertTrue(report['diffs']['templates/a.html'][0].startswith('[diff skipped'))
        self.assertTrue(report['truncated'])

    def test_long_line_capped(self):
        report = build_report({'templates/a.html': b'a' * 50000}, None, [], CLEAN)
        self.assertTrue(report['truncated'])
        for line in report['diffs']['templates/a.html']:
            self.assertLessEqual(len(line), 1000 + len('\u2026[truncated]'))
        self.assertTrue(any(line.endswith('\u2026[truncated]') for line in report['diffs']['templates/a.html']))

    def test_invalid_utf8_only_change(self):
        report = build_report({'templates/a.html': b'a\xffb\n'}, {'templates/a.html': b'a\xfeb\n'}, [], CLEAN)
        self.assertEqual(report['changed'], ['templates/a.html'])
        lines = report['diffs']['templates/a.html']
        self.assertEqual(len(lines), 1)
        self.assertTrue(lines[0].startswith('[bytes differ but text is identical after decoding'))
        self.assertIn(hashlib_sha(b'a\xffb\n'), lines[0])

    def test_crlf_only_change(self):
        report = build_report({'templates/a.html': b'a\r\nb\r\n'}, {'templates/a.html': b'a\nb\n'}, [], CLEAN)
        self.assertTrue(report['diffs']['templates/a.html'][0].startswith('[bytes differ but text is identical'))

    def test_changed_and_removed_binary_hashes(self):
        report = build_report({'static/a.png': b'new'}, {'static/a.png': b'old', 'static/b.png': b'gone'}, [], CLEAN)
        by_path = {b['path']: b for b in report['binaries']}
        self.assertEqual(by_path['static/a.png']['sha256'], hashlib_sha(b'new'))
        self.assertEqual(by_path['static/b.png']['sha256'], hashlib_sha(b'gone'))
        self.assertEqual(by_path['static/b.png']['status'], 'removed')


def hashlib_sha(data):
    import hashlib
    return hashlib.sha256(data).hexdigest()
