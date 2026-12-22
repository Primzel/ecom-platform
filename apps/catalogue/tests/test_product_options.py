"""#67: the eggs add-to-cart form renders product options, so products with options can be bought."""
from django.test import override_settings
from django.urls import reverse
from django_tenants.test.client import TenantClient
from oscar.core.loading import get_model

from apps.catalogue.tests.utils import TSHIRT, TenantTestCase, make_parent, make_standalone

AttributeOption = get_model('catalogue', 'AttributeOption')
AttributeOptionGroup = get_model('catalogue', 'AttributeOptionGroup')
Option = get_model('catalogue', 'Option')
Line = get_model('basket', 'Line')
GROUP_TYPES = {'select', 'radio', 'multi_select', 'checkbox'}


class EggsProductOptionTests(TenantTestCase):
    def setUp(self):
        storages = override_settings(STORAGES={
            'default': {'BACKEND': 'django.core.files.storage.FileSystemStorage'},
            'staticfiles': {'BACKEND': 'django.contrib.staticfiles.storage.StaticFilesStorage'},
        })
        storages.enable()
        self.addCleanup(storages.disable)
        self.client = TenantClient(self.tenant)
        group = AttributeOptionGroup.objects.create(name='ACME-TEST Colors', code='acme-test-colors')
        for value in ('red', 'blue'):
            AttributeOption.objects.create(group=group, option=value)
        self.options = [Option.objects.create(
            name='ACME-TEST {}'.format(kind), code='acme-test-{}'.format(kind.replace('_', '-')), type=kind,
            required=False, option_group=group if kind in GROUP_TYPES else None)
            for kind, _ in Option.TYPE_CHOICES]
        self.required = Option.objects.create(name='ACME-TEST Gift note', code='acme-test-gift-note', type='text',
                                              required=True)
        self.product = make_standalone('ACME-TEST-OPTIONS', price='15.00')
        self.product.product_options.set(self.options + [self.required])

    def detail(self, product=None):
        product = product or self.product
        response = self.client.get(product.get_absolute_url())
        self.assertEqual(response.status_code, 200)
        return response.content.decode()

    def test_every_option_type_is_rendered_in_the_form(self):
        html = self.detail()
        form = html[html.index('id="quick-view-add-to-basket-form"'):]
        form = form[:form.index('</form>')]
        for option in self.options + [self.required]:
            with self.subTest(option=option.type):
                # Dates use Oscar's three-select widget: <code>_month, _day, _year.
                self.assertRegex(form, r'name="{}(_month)?"'.format(option.code))
        self.assertRegex(form, r'name="acme-test-gift-note"[^>]*required|required[^>]*name="acme-test-gift-note"')

    def test_missing_required_option_is_refused_and_shown_next_to_the_field(self):
        response = self.client.post(reverse('basket:add', kwargs={'pk': self.product.pk}), {'quantity': 1})
        self.assertEqual(response.status_code, 302)
        self.assertFalse(Line.objects.filter(product=self.product).exists())
        html = self.detail()
        field = html[html.index('data-product-option="acme-test-gift-note"'):]
        field = field[:field.index('data-product-option', 1)]
        self.assertIn('invalid-feedback', field)

    def test_add_with_options_creates_a_line_with_them(self):
        response = self.client.post(reverse('basket:add', kwargs={'pk': self.product.pk}),
                                    {'quantity': 1, 'acme-test-gift-note': 'ACME-TEST note',
                                     'acme-test-text': 'ACME-TEST engraving'})
        self.assertEqual(response.status_code, 302)
        # Read the line directly: the basket page needs shipping methods, which this test store has none of.
        line = Line.objects.get(product=self.product)
        values = dict(line.attributes.values_list('option__code', 'value'))
        self.assertEqual(values['acme-test-gift-note'], 'ACME-TEST note')
        self.assertEqual(values['acme-test-text'], 'ACME-TEST engraving')

    def test_option_labels_are_escaped(self):
        self.required.name = 'ACME-TEST <script>alert(1)</script>'
        self.required.save()
        html = self.detail()
        self.assertNotIn('<script>alert(1)</script>', html)
        self.assertIn('&lt;script&gt;alert(1)&lt;/script&gt;', html)

    def test_parent_product_form_includes_class_options(self):
        parent = make_parent('ACME-TEST-TSHIRT', TSHIRT)
        parent.product_class.options.set([self.required])
        html = self.detail(parent)
        form = html[html.index('data-variant-form'):]
        form = form[:form.index('</form>')]
        self.assertIn('name="acme-test-gift-note"', form)
        self.assertNotIn('name="child_id"', form)

    def test_product_without_options_renders_no_option_fields(self):
        plain = make_standalone('ACME-TEST-PLAIN')
        self.assertNotIn('data-product-option', self.detail(plain))
