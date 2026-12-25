"""Final review ledger must-fix (T3/T4): `{% cycle … as x silent %}` rebinding, unpacking for-loops and bindings outside
the blocks of a template that extends another must not launder trust, in the upload lint or in the render guard.
All data is obviously fake (ACME-TEST)."""
from django.test import SimpleTestCase

from apps.themes.tests.test_safe_template_owned import AddressRows
from apps.themes.tests.test_store_validate import lint_one


def rules(source):
    return {e.rule for e in lint_one('acme-test-trust.html', source.encode())}


class LintTrustTests(SimpleTestCase):
    def test_trusted_forms_still_pass(self):
        self.assertEqual(rules('{% url "basket:summary" as link %}<a href="{{ link }}">x</a>'), set())
        self.assertEqual(rules('{% load menu_tags %}{% menu_tree as menu_items %}{% for menu_item in menu_items %}'
                               '<a href="{{ menu_item.url }}">x</a>{% endfor %}'), set())

    def test_cycle_as_silent_rebinds_a_trusted_url_name(self):
        source = ('{% url "basket:summary" as link %}{% cycle product.title product.title as link silent %}'
                  '<a href="{{ link }}">x</a>')
        self.assertIn('dynamic-markup', rules(source))

    def test_cycle_as_silent_rebinds_a_trusted_menu_loop_variable(self):
        source = ('{% load menu_tags %}{% menu_tree as menu_items %}{% for menu_item in menu_items %}'
                  '{% cycle product product as menu_item silent %}<a href="{{ menu_item.url }}">x</a>{% endfor %}')
        self.assertIn('dynamic-markup', rules(source))

    def test_unpacking_loop_over_trusted_menu_rows_is_untrusted(self):
        source = ('{% load menu_tags %}{% menu_tree as menu_items %}{% for menu_item, extra in menu_items %}'
                  '<a href="{{ menu_item.url }}">x</a>{% endfor %}')
        self.assertIn('dynamic-markup', rules(source))

    def test_unpacking_loop_over_products_cannot_use_safe(self):
        self.assertIn('unsafe-output', rules('{% for p, q in products %}{{ p.description|safe }}{% endfor %}'))

    def test_unpacking_loop_over_products_cannot_link_get_absolute_url(self):
        self.assertIn('dynamic-markup', rules('{% for p, q in products %}<a href="{{ q.get_absolute_url }}">x</a>'
                                              '{% endfor %}'))

    def test_binding_outside_blocks_of_an_extending_template_is_untrusted(self):
        source = ('{% extends "base.html" %}{% url "basket:summary" as product %}'
                  '{% block content %}<a href="{{ product }}">x</a>{% endblock %}')
        self.assertIn('dynamic-markup', rules(source))

    def test_binding_inside_a_block_of_an_extending_template_is_still_trusted(self):
        source = ('{% extends "base.html" %}{% block content %}{% url "basket:summary" as link %}'
                  '<a href="{{ link }}">x</a>{% endblock %}')
        self.assertEqual(rules(source), set())


class GuardTrustTests(AddressRows):
    """The render guard ties trust to objects, never names: rebinding cannot launder a foreign row."""

    def test_unpacking_loop_does_not_print_a_foreign_address(self):
        rendered = self.render('{% for a, b in pairs %}[{{ a.line1 }}|{{ b.line1 }}|{{ b.postcode }}]{% endfor %}',
                               extra={'pairs': [(self.mine, self.foreign)]})
        self.assert_no_foreign(rendered)

    def test_cycle_rebinding_does_not_print_a_foreign_address(self):
        rendered = self.render('{% for address in addresses %}{% cycle address address as x silent %}'
                               '[{{ x.line1 }}]{% endfor %}', extra={'addresses': [self.mine, self.foreign]})
        self.assert_no_foreign(rendered)
        self.assertIn('1 ACME-TEST Street', rendered)

    def test_with_rebinding_across_blocks_does_not_print_a_foreign_address(self):
        rendered = self.render('{% with x=addresses.0 %}{% block b %}[{{ x.line1 }}]{% endblock %}{% endwith %}',
                               extra={'addresses': [self.foreign]})
        self.assert_no_foreign(rendered)
