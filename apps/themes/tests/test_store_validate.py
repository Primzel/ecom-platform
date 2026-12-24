"""Store-tier upload lint (apps.themes.store_validate). All data is obviously fake (ACME-TEST)."""
import json
from pathlib import Path

from django.test import SimpleTestCase, override_settings

from apps.themes.store_validate import LintError, validate_store_package

FIXTURES = Path(__file__).parent / 'fixtures'
THEME = FIXTURES / 'acme-test-store-theme'
HOSTILE = FIXTURES / 'hostile'

# fixture file -> (rule, line of the offending token)
HOSTILE_CASES = {
    'variable-tenant.html': ('variable', 3),
    'variable-meta-attr.html': ('variable', 3),
    'variable-objects.html': ('variable', 3),
    'variable-session.html': ('variable', 3),
    'variable-meta.html': ('variable', 3),
    'variable-filter-arg.html': ('variable', 3),
    'include-admin.html': ('include-target', 3),
    'include-variable.html': ('include-target', 3),
    'include-missing.html': ('include-target', 3),
    'include-only-dashboard.html': ('include-target', 3),
    'extends-dashboard.html': ('include-target', 1),
    'forbidden-ssi.html': ('forbidden-tag', 3),
    'forbidden-debug.html': ('forbidden-tag', 3),
    'forbidden-templatetag.html': ('forbidden-tag', 3),
    'tag-library.html': ('tag-library', 3),
    'inline-script.html': ('inline-script', 3),
    'inline-onerror.html': ('inline-script', 3),
    'inline-javascript-url.html': ('inline-script', 3),
    'inline-csp-nonce.html': ('inline-script', 3),
    'filter-pprint.html': ('forbidden-filter', 3),
    'filter-stringformat.html': ('forbidden-filter', 3),
    'filter-dictsort-dotted.html': ('forbidden-filter', 3),
    'syntax-error.html': ('syntax', 3),
}
JS_CASES = {
    'js-eval.js': 3, 'js-new-function.js': 3, 'js-cookie.js': 3, 'js-importscripts.js': 3,
}


def load_package(root):
    files = {}
    for path in sorted(Path(root).rglob('*')):
        if path.is_file() and path.name != 'theme.json':
            files[path.relative_to(root).as_posix()] = path.read_bytes()
    manifest = json.loads((Path(root) / 'theme.json').read_text())
    return manifest, files


def lint_one(name, source=None):
    manifest, files = load_package(THEME)
    files['templates/hostile.html'] = source if source is not None else (HOSTILE / name).read_bytes()
    return [e for e in validate_store_package(manifest, files) if e.path == 'templates/hostile.html']


class StoreValidateTests(SimpleTestCase):
    def test_fixture_store_theme_passes(self):
        manifest, files = load_package(THEME)
        self.assertEqual(validate_store_package(manifest, files), [])

    def test_each_hostile_fixture_yields_exactly_its_rule_and_line(self):
        for name, (rule, line) in HOSTILE_CASES.items():
            with self.subTest(name):
                errors = lint_one(name)
                self.assertTrue(errors, name)
                self.assertEqual({e.rule for e in errors}, {rule}, errors)
                self.assertEqual({e.line for e in errors}, {line}, errors)

    def test_js_patterns(self):
        manifest, files = load_package(THEME)
        for name, line in JS_CASES.items():
            with self.subTest(name):
                files['static/js/a.js'] = (HOSTILE / name).read_bytes()
                errors = validate_store_package(manifest, files)
                self.assertEqual([(e.path, e.rule, e.line) for e in errors], [('static/js/a.js', 'js-pattern', line)])

    def test_collects_every_error_and_never_raises(self):
        manifest, files = load_package(THEME)
        files['templates/a.html'] = b'{% debug %}\n{{ request.session }}\n<script>x()</script>'
        files['templates/b.html'] = b'\xff\xfe not utf8'
        files['templates/c.html'] = b'{% if %}'
        files['static/js/a.js'] = b'eval(1)'
        errors = validate_store_package(manifest, files)
        self.assertEqual({(e.path, e.rule) for e in errors}, {
            ('templates/a.html', 'forbidden-tag'), ('templates/a.html', 'variable'),
            ('templates/a.html', 'inline-script'), ('templates/b.html', 'encoding'),
            ('templates/c.html', 'syntax'), ('static/js/a.js', 'js-pattern')})
        self.assertTrue(all(isinstance(e, LintError) and e.message for e in errors))

    def test_lint_error_is_frozen_and_serialisable(self):
        error = LintError(path='templates/a.html', line=1, rule='variable', message='m')
        with self.assertRaises(Exception):
            error.line = 2
        self.assertEqual(error.as_dict(), {'path': 'templates/a.html', 'line': 1, 'rule': 'variable', 'message': 'm'})

    def test_include_of_public_and_own_templates_is_allowed(self):
        self.assertEqual(lint_one(None, b'{% include "oscar/partials/alert_messages.html" %}'), [])
        self.assertEqual(lint_one(None, b'{% include "partials/acme-test-card.html" %}'), [])

    def test_include_path_traversal_is_refused(self):
        errors = lint_one(None, b'{% include "oscar/partials/../dashboard/index.html" %}')
        self.assertEqual({e.rule for e in errors}, {'include-target'})

    def test_include_with_filter_is_not_a_literal(self):
        errors = lint_one(None, b'{% include "partials/acme-test-card.html"|add:"x" %}')
        self.assertEqual({e.rule for e in errors}, {'include-target'})

    def test_dictsort_without_dot_is_allowed(self):
        self.assertEqual(lint_one(None, b'{% for x in products|dictsort:"title" %}{{ x }}{% endfor %}'), [])

    def test_script_with_src_and_no_body_is_allowed(self):
        self.assertEqual(lint_one(None, b'<script src="/static/x.js"></script>'), [])

    def test_literal_text_in_template_comment_or_text_is_not_a_variable(self):
        self.assertEqual(lint_one(None, b'<p>request.session {# {{ request.META }} #}</p>'), [])

    @override_settings(THEME_STORE_PUBLIC_TEMPLATES=('base.html',))
    def test_public_templates_come_from_settings(self):
        errors = lint_one(None, b'{% include "oscar/partials/alert_messages.html" %}')
        self.assertEqual({e.rule for e in errors}, {'include-target'})
