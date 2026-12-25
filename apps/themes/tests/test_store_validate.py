"""Store-tier upload lint (apps.themes.store_validate). All data is obviously fake (ACME-TEST)."""
import json
import time
from pathlib import Path

from django.core import checks
from django.test import SimpleTestCase, override_settings

from apps.themes.checks import check_store_tag_libraries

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
    'forbidden-querystring.html': ('forbidden-tag', 3),  # reflects request.GET, prints values unchecked
    'tag-library.html': ('tag-library', 3),
    'inline-script.html': ('inline-script', 3),
    'inline-onerror.html': ('inline-script', 3),
    'inline-javascript-url.html': ('inline-script', 3),
    'inline-csp-nonce.html': ({'inline-script', 'variable'}, 3),  # csp_nonce is a denied name too
    'filter-pprint.html': ('forbidden-filter', 3),
    'filter-stringformat.html': ('forbidden-filter', 3),
    'filter-dictsort-dotted.html': ('forbidden-filter', 3),
    'syntax-error.html': ('syntax', 3),
    'translate-literal.html': ({'literal-markup', 'inline-script'}, 3),
    'translate-underscore-literal.html': ({'literal-markup', 'inline-script'}, 3),
    'translate-as-literal.html': ('literal-markup', 3),
    'blocktrans-body-script.html': ('inline-script', 3),
    'markup-html-comment.html': ('forbidden-markup', 3),
    'markup-cdata.html': ('forbidden-markup', 3),
    'markup-declaration.html': ('forbidden-markup', 3),
    'markup-late-doctype.html': ('forbidden-markup', 3),
    'markup-noscript.html': ('forbidden-markup', 3),
    'markup-textarea.html': ('forbidden-markup', 3),
    'markup-style.html': ('forbidden-markup', 3),
    'markup-xmp.html': ('forbidden-markup', 3),
    'markup-plaintext.html': ('forbidden-markup', 3),
    'markup-iframe.html': ('forbidden-markup', 3),
    'markup-template.html': ('forbidden-markup', 3),
    'markup-title-tag-inside.html': ('forbidden-markup', 3),
    'unsafe-search-form-safe.html': ({'unsafe-output', 'variable'}, 3),
    'unsafe-literal-safe.html': ('unsafe-output', 3),
    'unsafe-safe-after-filter.html': ('unsafe-output', 3),
    'unsafe-autoescape-off.html': ('unsafe-output', 3),
    'unsafe-safeseq.html': ('unsafe-output', 3),
    'unsafe-title-safe.html': ('unsafe-output', 3),
    'unsafe-attr-safe.html': ('unsafe-output', 3),
    'reflect-form-data.html': ('variable', 3),
    'reflect-form-value.html': ('variable', 3),
    'reflect-cleaned-data.html': ('variable', 3),
    'reflect-resolver-match.html': ('variable', 3),
    'reflect-loop-value.html': ('variable', 3),
    'unsafe-safe-rebound-with.html': ('unsafe-output', 3),
    'unsafe-safe-rebound-firstof.html': ('unsafe-output', 3),
    'unsafe-safe-other-path.html': ('unsafe-output', 3),
    'unsafe-safe-content-field.html': ('unsafe-output', 3),
    'unsafe-safe-loop-other-seq.html': ('unsafe-output', 3),
    'url-with-evil-url.html': ({'variable', 'dynamic-markup'}, 3),
    'url-firstof-as-url.html': ('dynamic-markup', 3),
    'url-search-form-next.html': ({'variable', 'dynamic-markup'}, 3),
    'url-resolver-kwargs.html': ({'variable', 'dynamic-markup'}, 3),
    'url-untrusted-link-url.html': ('dynamic-markup', 3),
    'url-prefix-in-if.html': ('dynamic-markup', 3),
    'url-trusted-then-untrusted.html': ('dynamic-markup', 3),
    'url-trusted-in-if-else-evil.html': ('dynamic-markup', 3),
    'menu-shadow-with-name.html': ({'dynamic-markup', 'variable'} - {'variable'}, 3),
    'menu-rebound-as.html': ('dynamic-markup', 3),
    'menu-footer-shadowed.html': ('dynamic-markup', 3),
    'menu-loop-var-reused.html': ('dynamic-markup', 3),
    'menu-url-outside-loop.html': ('dynamic-markup', 3),
    'menu-footer-columns-rebound.html': ('dynamic-markup', 3),
    'include-rebinds-homepage-url.html': ('dynamic-markup', 3),
    'branch-target-variable.html': ('dynamic-markup', 3),
    'branch-href-literal.html': ('dynamic-markup', 3),
    'markup-title-in-if.html': ('forbidden-markup', 3),
    'markup-title-close-in-if.html': ('forbidden-markup', 3),
    'markup-title-unclosed.html': ('forbidden-markup', 3),
    'url-with-split.html': ('dynamic-markup', 3),
    'url-for-loop.html': ('dynamic-markup', 3),
    'url-firstof.html': ('dynamic-markup', 3),
    'url-search-form-value.html': ({'variable', 'dynamic-markup'}, 3),
    'url-search-form-data.html': ({'variable', 'dynamic-markup'}, 3),
    'url-plain-variable.html': ('dynamic-markup', 3),
    'url-literal-prefix-wrong.html': ('dynamic-markup', 3),
    'conditional-event-attr.html': ({'inline-script', 'dynamic-markup'}, 3),
    'conditional-href-attr.html': ('dynamic-markup', 3),
    'attr-name-variable.html': ('dynamic-markup', 3),
    'dynamic-with-javascript.html': ({'dynamic-markup', 'literal-markup'}, 3),
    'dynamic-with-data-url.html': ('dynamic-markup', 3),
    'dynamic-filter-block.html': ('dynamic-markup', 3),
    'dynamic-tag-name.html': ('dynamic-markup', 3),
    'dynamic-tag-name-middle.html': ('dynamic-markup', 3),
    'dynamic-attr-name.html': ('dynamic-markup', 3),
    'dynamic-script-body-var.html': ('dynamic-markup', 3),
    'dynamic-script-body-block.html': ('dynamic-markup', 3),
    'dynamic-literal-add.html': ('dynamic-markup', 3),
    'dynamic-literal-join.html': ('dynamic-markup', 3),
    'dynamic-with-equals.html': ('dynamic-markup', 3),
    'dynamic-include-with-on.html': ('dynamic-markup', 3),
    'variable-request-get.html': ('variable', 3),
    'variable-request-post.html': ('variable', 3),
    'variable-request-full-path.html': ('variable', 3),
    'line-too-long.html': ('line-too-long', 3),
    'unclosed-var.html': ('unclosed-tag', 3),
    'unclosed-block.html': ('unclosed-tag', 3),
    'unclosed-comment.html': ('unclosed-tag', 3),
    'split-script-comment.html': ('inline-script', 3),
    'split-onerror-comment.html': ('inline-script', 3),
    'split-javascript-comment.html': ('inline-script', 3),
    'split-script-literal.html': ({'literal-markup', 'inline-script'}, 3),
    'split-script-block-tag.html': ('inline-script', 3),
    'literal-markup-arg.html': ({'literal-markup', 'dynamic-markup'}, 3),
    'literal-javascript-filter-arg.html': ('literal-markup', 3),
    'event-slash.html': ('inline-script', 3),
    'event-gt-in-attr.html': ('inline-script', 3),
    'event-if-gt-in-tag.html': ({'inline-script', 'dynamic-markup'}, 3),
    'entity-javascript.html': ('inline-script', 3),
    'entity-javascript-tab.html': ('inline-script', 3),
    'entity-vbscript.html': ('inline-script', 3),
    'srcdoc.html': ({'inline-script', 'forbidden-markup'}, 3),
    'script-unclosed.html': ('inline-script', 3),
    'script-selfclosing.html': ('inline-script', 3),
    'script-body-after-tags.html': ('inline-script', 3),
    'external-script-https.html': ('external-source', 3),
    'external-script-protocol-relative.html': ('external-source', 3),
    'external-iframe-data.html': ('forbidden-markup', 3),
    'element-base.html': ('forbidden-element', 3),
    'element-meta-refresh.html': ('forbidden-element', 3),
    'element-object.html': ('forbidden-markup', 3),
    'element-embed.html': ('forbidden-markup', 3),
    'script-block-onbodyload.html': ('script-block', 3),
    'script-block-extratracking.html': ('script-block', 3),
    'form-action-absolute.html': ('form-action', 3),
    'form-action-protocol-relative.html': ('form-action', 3),
    'form-action-backslash.html': ('form-action', 3),
    'formaction-absolute.html': ('form-action', 3),
    'meta-http-equiv.html': ('forbidden-element', 3),
}
JS_CASES = {
    'js-eval-spaced.js': 3, 'js-bare-function.js': 3, 'js-cookie-spaced.js': 3, 'js-eval.js': 3, 'js-new-function.js': 3, 'js-cookie.js': 3, 'js-importscripts.js': 3,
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
    files['templates/partials/hostile.html'] = source if source is not None else (HOSTILE / name).read_bytes()
    return [e for e in validate_store_package(manifest, files) if e.path == 'templates/partials/hostile.html']


class StoreValidateTests(SimpleTestCase):
    def test_fixture_store_theme_passes(self):
        manifest, files = load_package(THEME)
        self.assertEqual(validate_store_package(manifest, files), [])

    def test_each_hostile_fixture_yields_exactly_its_rule_and_line(self):
        for name, (rule, line) in HOSTILE_CASES.items():
            with self.subTest(name):
                errors = lint_one(name)
                self.assertTrue(errors, name)
                self.assertEqual({e.rule for e in errors}, {rule} if isinstance(rule, str) else rule, errors)
                self.assertEqual({e.line for e in errors}, {line}, errors)

    def test_deeply_nested_variables_are_linted(self):
        """The lint sees variables at any nesting depth (its walk used to stop at an object depth of 12)."""
        for depth in (1, 3, 8, 40):
            source = ('{% if product %}' * depth + '{{ request.session }}' + '{% endif %}' * depth).encode()
            with self.subTest(depth=depth):
                self.assertIn('variable', {e.rule for e in lint_one('acme-test-nested.html', source)})

    def test_js_patterns(self):
        manifest, files = load_package(THEME)
        for name, line in JS_CASES.items():
            with self.subTest(name):
                files['static/js/a.js'] = (HOSTILE / name).read_bytes()
                errors = validate_store_package(manifest, files)
                self.assertEqual([(e.path, e.rule, e.line) for e in errors], [('static/js/a.js', 'js-pattern', line)])

    def test_relative_form_actions_are_fine(self):
        for action in ('', '/search/', '?q=acme-test', '#acme-test', "{% url 'basket:summary' %}"):
            with self.subTest(action=action):
                source = ('<form action="%s" method="post"><button formaction="%s">ACME-TEST</button></form>'
                          % (action, action)).encode()
                self.assertEqual(lint_one('x', source), [])

    def test_platform_only_templates_cannot_be_shipped(self):
        manifest, files = load_package(THEME)
        for name in ('oscar/checkout/partials/stripe.html', 'oscar/checkout/partials/paypal.html',
                     'oscar/checkout/preview.html', 'oscar/checkout/payment_details.html'):
            with self.subTest(name):
                package = dict(files, **{'templates/' + name: b'<p>ACME-TEST</p>'})
                errors = [e for e in validate_store_package(manifest, package) if e.path == 'templates/' + name]
                self.assertEqual([(e.rule, e.line) for e in errors], [('platform-template', 1)])

    def test_script_block_list_is_a_setting(self):
        from django.conf import settings
        self.assertIn('onbodyload', settings.THEME_STORE_SCRIPT_BLOCKS)
        self.assertIn('extratracking', settings.THEME_STORE_SCRIPT_BLOCKS)
        with self.settings(THEME_STORE_SCRIPT_BLOCKS=frozenset({'content'})):
            errors = lint_one('x', b'{% extends "oscar/layout.html" %}\n{% block content %}<p>ACME-TEST</p>{% endblock %}')
        self.assertEqual({e.rule for e in errors}, {'script-block'})

    def test_collects_every_error_and_never_raises(self):
        manifest, files = load_package(THEME)
        files['templates/partials/a.html'] = b'{% debug %}\n{{ request.session }}\n<script>x()</script>'
        files['templates/partials/b.html'] = b'\xff\xfe not utf8'
        files['templates/partials/c.html'] = b'{% if %}'
        files['static/js/a.js'] = b'eval(1)'
        errors = validate_store_package(manifest, files)
        self.assertEqual({(e.path, e.rule) for e in errors}, {
            ('templates/partials/a.html', 'forbidden-tag'), ('templates/partials/a.html', 'variable'),
            ('templates/partials/a.html', 'inline-script'), ('templates/partials/b.html', 'encoding'),
            ('templates/partials/c.html', 'syntax'), ('static/js/a.js', 'js-pattern')})
        self.assertTrue(all(isinstance(e, LintError) and e.message for e in errors))

    def test_lint_error_is_frozen_and_serialisable(self):
        error = LintError(path='templates/partials/a.html', line=1, rule='variable', message='m')
        with self.assertRaises(Exception):
            error.line = 2
        self.assertEqual(error.as_dict(), {'path': 'templates/partials/a.html', 'line': 1, 'rule': 'variable',
                                           'message': 'm'})

    def test_include_of_public_and_own_templates_is_allowed(self):
        self.assertEqual(lint_one(None, b'{% include "oscar/partials/alert_messages.html" %}'), [])
        self.assertEqual(lint_one(None, b'{% include "partials/acme-test-card.html" %}'), [])

    def test_include_path_traversal_is_refused(self):
        errors = lint_one(None, b'{% include "oscar/partials/../dashboard/index.html" %}')
        self.assertEqual({e.rule for e in errors}, {'include-target'})

    def test_include_with_filter_is_not_a_literal(self):
        errors = lint_one(None, b'{% include "partials/acme-test-card.html"|add:"x" %}')
        self.assertIn('include-target', {e.rule for e in errors})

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

    def test_manifest_tier_must_be_store(self):
        manifest, files = load_package(THEME)
        manifest['tier'] = 'partner'
        self.assertEqual([(e.path, e.rule) for e in validate_store_package(manifest, files)],
                         [('theme.json', 'manifest-tier')])

    def test_public_glob_star_does_not_cross_a_slash(self):
        errors = lint_one(None, b'{% include "oscar/partials/sub/x.html" %}')
        self.assertEqual({e.rule for e in errors}, {'include-target'})
        self.assertEqual(lint_one(None, b'{% extends "oscar/layout.html" %}'), [])

    def test_oversized_template_is_refused_without_parsing(self):
        errors = lint_one(None, b'a' * (512 * 1024 + 1))
        self.assertEqual([e.rule for e in errors], ['file-too-large'])

    def test_adversarial_512kb_template_lints_quickly(self):
        """Lint time must grow linearly with the template, so a hostile upload cannot pin a worker. Checked as a
        ratio, not a fixed wall-clock budget, so a slow CI runner does not fail it: four times the input must take
        well under 16 times as long (quadratic). The absolute ceiling only catches a catastrophic regression."""
        def lines(unit, total, width=8000):
            row = unit * (width // len(unit)) + '\n'
            return row * (total // len(row))

        def seconds(source):  # best of three, to keep scheduler noise out of the ratio
            timings = []
            for _ in range(3):
                started = time.monotonic()
                lint_one(None, source)
                timings.append(time.monotonic() - started)
            return min(timings)

        for unit in ('<a', '<a ', '<script>', '{# #}<a on', '<a x="', '<a{{ x }}', 'a{{ x }}<', '<title>', '<!--',
                     '<b{% if x %}'):
            with self.subTest(unit):
                small = seconds(lines(unit, 128 * 1024 - 250).encode())
                large = seconds(lines(unit, 512 * 1024 - 1000).encode())
                self.assertLess(large, 10.0)
                self.assertLess(large, 8 * max(small, 0.01))

    def test_adversarial_js_lints_quickly(self):
        manifest, files = load_package(THEME)
        for source in ('eval ' * 100000, 'new ' + ' ' * 400000 + 'x', 'document' + ' ' * 200000 + 'x'):
            files['static/js/a.js'] = source.encode()
            started = time.monotonic()
            validate_store_package(manifest, files)
            self.assertLess(time.monotonic() - started, 2.0)

    def test_static_paths_named_script_are_allowed(self):
        self.assertEqual(lint_one(None, b"{% load static %}<script src=\"{% static 'js/script.js' %}\"></script>"), [])

    def test_store_libraries_must_be_a_subset_of_platform_libraries(self):
        self.assertEqual(check_store_tag_libraries(), [])
        with override_settings(THEME_STORE_ALLOWED_TAG_LIBRARIES=frozenset({'i18n', 'acme_test_unlisted'})):
            result = check_store_tag_libraries()
        self.assertEqual([(e.id, e.level) for e in result], [('themes.E001', checks.ERROR)])
        self.assertIn('acme_test_unlisted', result[0].msg)

    def test_unclosed_opener_flood_is_rejected_quickly(self):
        for source in ('{{' * 260000, '{%' * 260000, '{#' * 260000, ('{{ a }}{{' * 800 + '\n') * 70):
            with self.subTest(source[:6]):
                started = time.monotonic()
                errors = lint_one(None, source.encode())
                self.assertLess(time.monotonic() - started, 1.0)
                self.assertTrue({e.rule for e in errors} <= {'line-too-long', 'unclosed-tag'} and errors)

    def test_leading_doctype_and_plain_title_are_allowed(self):
        self.assertEqual(lint_one(None, b'<!DOCTYPE html>\n<title>ACME-TEST</title><p>x</p>'), [])
        self.assertEqual(lint_one(None, b'{% load i18n %}\n<!doctype html>\n<p>x</p>'), [])

    def test_translated_plain_text_is_allowed(self):
        self.assertEqual(lint_one(None, b'{% load i18n %}{% trans "Add to basket" %}{{ _("Basket") }}'), [])

    def test_every_request_input_name_is_denied(self):
        for name in ('GET', 'POST', 'FILES', 'body', 'META', 'headers', 'COOKIES', 'get_full_path',
                     'build_absolute_uri', 'path_info'):
            with self.subTest(name):
                errors = lint_one(None, ('{{ request.%s }}' % name).encode())
                self.assertEqual({e.rule for e in errors}, {'variable'})

    def test_ordinary_words_containing_script_are_allowed(self):
        for word in ('Description', 'Subscription', 'Postscript', 'Manuscript', 'Transcript'):
            with self.subTest(word):
                source = ('{%% load i18n %%}{%% trans "%s" %%}{{ "%s" }}{{ _("%s") }}' % (word, word, word)).encode()
                self.assertEqual(lint_one(None, source), [])

    def test_script_schemes_in_literals_are_refused_however_spelled(self):
        for literal in ('java\tscript:x', 'JaVaScRiPt:x', '&#106;avascript:x', 'vb\tscript:x', 'java&#9;script:x',
                        'srcdoc=x', '<script', 'a > b'):
            with self.subTest(literal):
                errors = lint_one(None, ('{{ "%s" }}' % literal).encode())
                self.assertIn('literal-markup', {e.rule for e in errors})

    def test_body_is_denied_only_on_the_request(self):
        self.assertEqual({e.rule for e in lint_one(None, b'{{ request.body }}')}, {'variable'})
        self.assertEqual(lint_one(None, b'{{ article.body }}{{ product.body|truncatewords:3 }}'), [])

    def assert_passes(self, sources):
        for source in sources:
            with self.subTest(source):
                self.assertEqual(lint_one(None, source.encode()), [])

    def test_title_may_hold_template_output(self):
        self.assert_passes([
            '{% load i18n %}<!DOCTYPE html>\n<html><head>\n<title>{% block title %}{% trans "Shop" %}{% endblock %}'
            '</title>\n</head><body>{% block content %}{% endblock %}</body></html>',
            '<title>{{ product.title }} | ACME-TEST</title>',
            '<title>\n  {% block title %}ACME-TEST{% endblock %}\n</title>',
        ])

    def test_conditional_boolean_attributes_are_allowed(self):
        self.assert_passes([
            '<select><option value="1" {% if x %}selected{% endif %}>A</option></select>',
            '<input type="checkbox" {% if x %}checked{% else %}disabled{% endif %}>',
            '<button {% if x %}disabled="disabled"{% elif y %}hidden{% endif %}>ACME-TEST</button>',
            '<input{% if a %} required readonly{% endif %}>',
            '<a class="btn {% if x %}active{% endif %}" id="a">ACME-TEST</a>',
            '<details {% if x %}open{% endif %}><summary>x</summary></details>',
        ])

    def test_with_and_include_literals_may_hold_text_with_a_colon(self):
        self.assert_passes([
            '{% with acme_test_a="Sale: 50%" %}{{ acme_test_a }}{% endwith %}',
            '{% with acme_test_a="https://shop.example.test/x" %}{{ acme_test_a }}{% endwith %}',
            '{% include "partials/acme-test-card.html" with item="Metadata: x" only %}',
        ])

    def test_trusted_url_starts_are_allowed(self):
        self.assert_passes([
            '<a href="{{ product.get_absolute_url }}">x</a>',
            '<a href="{{ category.get_absolute_url|urlencode }}">x</a>',
            '<a href="{{ homepage_url }}">x</a>',
            '{% url \'basket:summary\' as basket_url %}<a href="{{ basket_url }}">x</a>',
            '{% load image_tags %}{% oscar_thumbnail product.image "100x100" as thumb %}<img src="{{ thumb.url }}">',
            '{% for p in products %}<a href="{{ p.get_absolute_url }}">x</a>{% endfor %}',
            '<a href="{{ product.get_absolute_url }}?ref=1">x</a>',
            '<a href="{% url \'basket:summary\' %}">x</a>',
            '{% load static theme_tags %}<img src="{% theme_static \'img/a.png\' %}"><img src="{% static \'a.png\' %}">',
            '<a href="/{{ category.slug }}/">x</a>',
            '<a href="?page={{ page_obj.next_page_number }}">x</a>',
            '<a href="#{{ product.id }}">x</a><a href="mailto:{{ user.email }}">x</a>',
            '<a href="{% if x %}/a{% else %}/b{% endif %}">x</a>',
        ])

    def test_total_template_size_is_capped_before_linting(self):
        manifest, files = load_package(THEME)
        for number in range(11):
            files[f'templates/partials/acme-test-big-{number}.html'] = b'a' * (500 * 1024)
        errors = validate_store_package(manifest, files)
        self.assertEqual([e.rule for e in errors], ['package-too-large'])

    def test_safe_is_allowed_only_for_rich_text_fields(self):
        self.assert_passes([
            '{{ product.description|safe }}', '{{ flatpage.content|safe }}', '{{ category.description|safe }}',
            '{% for p in products %}{{ p.description|safe }}{% endfor %}',
            '{% for p in page_obj %}<div>{{ p.description|safe }}</div>{% endfor %}',
            '{% autoescape on %}{{ x }}{% endautoescape %}',
            '<title>{{ product.title }}</title><a title="{{ product.title }}">x</a>',
        ])

    def test_form_fields_render_helpers_are_allowed(self):
        self.assert_passes([
            '{{ search_form.q }}',
            '{% for field in form %}{{ field }}{{ field.label }}{{ field.errors }}{{ field.id_for_label }}'
            '{{ field.html_name }}{{ field.help_text }}{% endfor %}',
            '{{ form.q }}{{ form.non_field_errors }}',
        ])

    def test_store_menu_and_footer_patterns_pass(self):
        manifest, files = load_package(THEME)
        for name in ('templates/partials/acme-test-nav.html', 'templates/partials/acme-test-footer.html'):
            self.assertIn(name, files)
        self.assertEqual(validate_store_package(manifest, files), [])

    def test_new_tab_attributes_in_a_start_tag_are_allowed(self):
        self.assert_passes([
            '{% load menu_tags %}{% menu_tree as m %}{% for i in m %}<a href="{{ i.url }}"{% if i.new_tab %} '
            'target="_blank" rel="noopener noreferrer"{% endif %}>{{ i.label }}</a>{% endfor %}',
            '<a href="/a" {% if x %}target="_blank"{% else %}rel="nofollow noopener noreferrer"{% endif %}>x</a>',
        ])

    def test_unrelated_include_with_keywords_are_allowed(self):
        self.assert_passes(['{% include "partials/acme-test-card.html" with item=product only %}'])
