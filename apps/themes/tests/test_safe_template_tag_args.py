"""Final review, Important 4 (org rule 1, ledger 13b): simple- and inclusion-tag arguments and {% url %}'s view name
get the printable check, and any exception raised while rendering a store-tier template is logged without its
message (class name and template name only) and replaced by a generic StoreRenderError. All data is obviously fake (ACME-TEST)."""
import logging
from unittest import mock

from django.template import Context
from django.urls import NoReverseMatch

from apps.themes import safe_template
from apps.themes.safe_template import StoreTierTemplate
from apps.themes.tests.test_safe_template import django_engine
from apps.themes.tests.test_safe_template_owned import AddressRows

FOREIGN_TEXT = ('ACME-OTHER', 'AC9 9OT', '2025550199', '9 ACME-OTHER Road', 'Bo ')


class RootCapture(logging.Handler):
    """Every record any logger emits, formatted with its exception text, for the leak check."""

    def __init__(self):
        super().__init__(logging.DEBUG)
        self.lines = []

    def emit(self, record):
        text = record.getMessage()
        if record.exc_info:
            text += '\n' + logging.Formatter().formatException(record.exc_info)
        self.lines.append(text)


class TagArgumentTests(AddressRows):
    def setUp(self):
        super().setUp()
        self.capture = RootCapture()
        logging.getLogger().addHandler(self.capture)
        self.addCleanup(logging.getLogger().removeHandler, self.capture)

    def assert_nothing_foreign_logged(self, *extra_text):
        joined = '\n'.join(self.capture.lines + list(extra_text))
        for text in FOREIGN_TEXT:
            self.assertNotIn(text, joined)

    def render_or_error(self, source):
        try:
            return self.render(source, extra={'addresses': [self.foreign]}), None
        except Exception as error:  # the page may 500, but must not carry the address anywhere
            return '', error

    def test_category_tree_depth_with_a_foreign_address_leaks_nothing(self):
        source = ('{% load category_tags %}{% with address=addresses.0 %}'
                  '{% category_tree depth=address as tree %}{% for c in tree %}{{ c }}{% endfor %}{% endwith %}')
        with self.assertLogs('primzel.themes', level='WARNING') as logs:
            rendered, error = self.render_or_error(source)
        self.assertTrue(any('part=tag-argument' in line for line in logs.output), logs.output)
        self.assert_nothing_foreign_logged(rendered, str(error or ''), *logs.output)
        if error is not None:
            self.assertIsNone(error.__cause__)
            self.assertIsNone(error.__context__)

    def test_simple_tag_positional_argument_is_blanked(self):
        source = ('{% load image_tags %}{% with address=addresses.0 %}{% oscar_thumbnail address "x10" as t %}'
                  '[{{ t.url }}]{% endwith %}')
        with self.assertLogs('primzel.themes', level='WARNING') as logs:
            rendered, error = self.render_or_error(source)
        self.assertTrue(any('part=tag-argument' in line for line in logs.output), logs.output)
        self.assert_nothing_foreign_logged(rendered, str(error or ''), *logs.output)

    def test_allowed_arguments_still_reach_tags(self):
        self.assertEqual(self.render('{% load category_tags %}{% category_tree depth=1 as tree %}'
                                     '{% if tree is not None %}ok{% endif %}'), 'ok')
        from django.template import Context as PlainContext
        from django.test import RequestFactory
        context = PlainContext({})  # a nested render ({% render_product %}): no Context.request
        self.assertTrue(safe_template._tag_argument_allowed(context, RequestFactory().get('/')))
        self.assertFalse(safe_template._tag_argument_allowed(context, object()))
        self.assertTrue(safe_template._tag_argument_allowed(context, self.product))
        self.assertTrue(safe_template._tag_argument_allowed(context, None))
        self.assertTrue(safe_template._tag_argument_allowed(context, 3))
        self.assertFalse(safe_template._tag_argument_allowed(context, self.foreign))
        self.assertFalse(safe_template._tag_argument_allowed(context, self.other))

    def test_url_view_name_from_a_foreign_address_renders_empty(self):
        rendered, error = self.render_or_error('{% with address=addresses.0 %}[{% url address %}]{% endwith %}')
        self.assertIsNone(error)
        self.assertEqual(rendered, '[]')
        self.assert_nothing_foreign_logged(rendered)


class RenderErrorScrubTests(AddressRows):
    def test_type_error_is_logged_with_class_and_template_name_only(self):
        template = StoreTierTemplate('{{ value|add:other }}{% load category_tags %}{% category_tree depth="x" as t %}',
                                     engine=django_engine(), name='acme-test/scrub.html')
        capture = RootCapture()
        logging.getLogger().addHandler(capture)
        self.addCleanup(logging.getLogger().removeHandler, capture)
        with self.assertLogs('primzel.themes', level='ERROR') as logs, \
                self.assertRaises(safe_template.StoreRenderError) as caught:
            template.render(Context({'value': 'ACME-OTHER secret', 'other': 1}))
        self.assertIn('store_theme_render_error template=acme-test/scrub.html error=', logs.output[-1])
        self.assertNotIn('ACME-OTHER', str(caught.exception))
        self.assertIsNone(caught.exception.__context__)
        self.assertTrue(caught.exception.__suppress_context__ or caught.exception.__context__ is None)
        self.assertNotIn('ACME-OTHER', '\n'.join(capture.lines))

    def test_every_exception_class_is_scrubbed_including_no_reverse_match(self):
        email = 'acme-test-owner@example.test'
        template = StoreTierTemplate('{% url contact %}', engine=django_engine(), name='acme-test/url-scrub.html')
        capture = RootCapture()
        logging.getLogger().addHandler(capture)
        self.addCleanup(logging.getLogger().removeHandler, capture)
        with self.assertLogs('primzel.themes', level='ERROR') as logs, \
                self.assertRaises(safe_template.StoreRenderError) as caught:
            template.render(Context({'contact': email}))
        error = caught.exception
        self.assertEqual(logs.output[-1].split(':', 2)[-1],
                         'store_theme_render_error template=acme-test/url-scrub.html error=NoReverseMatch')
        self.assertNotIsInstance(error, NoReverseMatch)  # Django's handlers and Sentry see the generic class only
        self.assertNotIn(email, str(error))
        self.assertIsNone(error.__context__)
        self.assertIsNone(error.__cause__)
        self.assertNotIn(email, '\n'.join(capture.lines))
        # The DEBUG error page: the exception shown, and any chained one, carry no message from the original.
        from django.views.debug import ExceptionReporter
        reporter = ExceptionReporter(None, type(error), error, error.__traceback__)
        data = reporter.get_traceback_data()
        self.assertNotIn(email, str(data.get('exception_value')))
        self.assertEqual({frame.get('exc_cause') for frame in reporter.get_traceback_frames()}, {None})

    def test_nested_store_errors_are_not_wrapped_twice(self):
        inner = safe_template.StoreRenderError(KeyError)
        template = StoreTierTemplate('{{ boom }}', engine=django_engine(), name='acme-test/nested.html')
        with mock.patch.object(StoreTierTemplate, '_render_guarded', side_effect=inner), \
                self.assertRaises(safe_template.StoreRenderError) as caught:
            template.render(Context({}))
        self.assertIs(caught.exception, inner)
