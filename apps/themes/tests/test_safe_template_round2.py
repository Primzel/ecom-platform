"""Task 13b fix round 2: {% querystring %} is refused at store tier, {% url %} arguments must be printable (and a
refused one never raises), unmoderated reviews are refused as values at every step, and |dictsort keys are a single
allow-listed name. All data is obviously fake (ACME-TEST / ACME-OTHER).
"""
from django.template import TemplateSyntaxError
from django.urls import reverse
from oscar.core.loading import get_model

from apps.themes.safe_template import StoreTierTemplate
from apps.themes.tests.test_safe_template import django_engine
from apps.themes.tests.test_safe_template_leaks import LeakRows


class QuerystringTests(LeakRows):
    def test_querystring_is_refused_at_compile_time(self):
        for source in ('{% querystring page=2 %}', '{% if 1 %}{% querystring %}{% endif %}',
                       '{% block b %}{% querystring request.GET q=1 %}{% endblock %}',
                       '{% querystring page=2 as q %}{{ q }}'):
            with self.subTest(source=source):
                with self.assertRaises(TemplateSyntaxError):
                    StoreTierTemplate(source, engine=django_engine())

    def test_platform_templates_keep_querystring(self):
        from django.template import Template
        Template('{% querystring page=2 %}', engine=django_engine())  # compiles: only store tier refuses it


class UrlArgumentTests(LeakRows):
    def test_a_non_printable_argument_renders_empty_and_never_raises(self):
        crafted = {'addresses': [self.foreign, self.mine]}
        for source in ("{% url 'customer:order' addresses.0 %}", "{% url 'customer:order' order_number=addresses.0 %}",
                       "[{% url 'customer:order' addresses.0 as u %}{{ u }}]",
                       "{% url 'customer:wishlists-detail' key=addresses.0 %}"):
            with self.subTest(source=source):
                rendered = self.render(source, extra=crafted)
                self.assert_no_leak(rendered)
                self.assertEqual(rendered.strip('[]'), '')

    def test_printable_arguments_still_reverse(self):
        rendered = self.render("{% url 'customer:order' order_number='ACME-TEST-1' %}|"
                               "{% url 'checkout:user-address-update' pk=addresses.0.id %}|"
                               "{% url 'customer:order' 'ACME-TEST-2' as u %}{{ u }}",
                               extra={'addresses': self.view_addresses()})
        self.assertEqual(rendered, '|'.join((reverse('customer:order', kwargs={'order_number': 'ACME-TEST-1'}),
                                             reverse('checkout:user-address-update', kwargs={'pk': self.mine.id}),
                                             reverse('customer:order', args=['ACME-TEST-2']))))

    def test_an_unknown_view_name_fails_the_render_without_its_message(self):
        # Django raises NoReverseMatch; a store-tier render replaces it with the generic StoreRenderError (final review
        # round 2: every exception class is scrubbed), and `as var` still binds ''.
        from apps.themes.safe_template import StoreRenderError
        with self.assertLogs('primzel.themes', 'ERROR'), self.assertRaises(StoreRenderError) as caught:
            self.render("{% url 'acme-test-no-such-view' %}")
        self.assertNotIn('acme-test-no-such-view', str(caught.exception))
        self.assertEqual(self.render("[{% url 'acme-test-no-such-view' as u %}{{ u }}]"), '[]')


class UnmoderatedReviewTests(LeakRows):
    def setUp(self):
        super().setUp()
        from apps.dashboard.configurable_menu.tests.utils import make_product
        ProductReview = get_model('reviews', 'ProductReview')
        self.quiet = make_product('ACME-TEST Quiet')
        for status, title in ((ProductReview.FOR_MODERATION, 'ACME-OTHER pending title'),
                              (ProductReview.REJECTED, 'ACME-OTHER rejected title')):
            ProductReview.objects.create(product=self.quiet, user=None, name='ACME-OTHER Reviewer',
                                         email='acme-other-reviewer@example.test', score=2, title=title,
                                         body='ACME-OTHER body', status=status)

    def test_unmoderated_reviews_are_refused_as_values(self):
        extra = {'products': [self.quiet]}
        for body in ('{{ p.reviews.first.title }}', '{{ p.reviews.first }}', '{{ p.reviews.all.0.title }}',
                     '{{ p.reviews.all.1.score }}', '{% if p.reviews.first %}yes{% endif %}',
                     '{% for r in p.reviews.all %}[{{ r.title }}|{{ r.score }}|{% if r %}yes{% endif %}]{% endfor %}',
                     '{% with r=p.reviews.all|first %}{{ r.title }}{% if r %}yes{% endif %}{% endwith %}',
                     '{% with r=p.reviews.all|slice:"1:"|first %}{% if r %}yes{% endif %}{% endwith %}',
                     '{{ p.reviews.all|first }}', '{% for r in p.reviews.all|slice:":2" %}{{ r.body }}{% endfor %}',
                     '{% for r in p.reviews.all %}{% firstof r.title r %}{% endfor %}'):
            with self.subTest(body=body):
                rendered = self.render('{% for p in products %}' + body + '{% endfor %}', extra=extra)
                self.assert_no_leak(rendered)
                self.assertNotIn('yes', rendered)
                self.assertNotIn('2', rendered.replace('[||]', ''))

    def test_approved_reviews_still_render(self):
        rendered = self.render('{{ product.reviews.first.title }}|{% for r in product.reviews.all %}'
                               '{% if r %}<{{ r.title }}>{% endif %}{% endfor %}')
        self.assertEqual(rendered, 'ACME-TEST review|<ACME-TEST review>')


class DictsortTests(LeakRows):
    def setUp(self):
        super().setUp()
        from apps.dashboard.configurable_menu.tests.utils import make_product
        self.second = make_product('ACME-TEST Another')

    def products(self):
        return {'products': [self.product, self.second]}

    def test_a_single_allow_listed_name_sorts(self):
        self.assertEqual(self.render('{% for p in products|dictsort:"title" %}{{ p.title }};{% endfor %}',
                                     extra=self.products()), 'ACME-TEST Another;ACME-TEST Product;')
        self.assertEqual(self.render('{% for p in products|dictsortreversed:"title" %}{{ p.title }};{% endfor %}',
                                     extra=self.products()), 'ACME-TEST Product;ACME-TEST Another;')
        rows = {'products': [{'title': 'b'}, {'title': 'a'}]}
        self.assertEqual(self.render('{% for r in products|dictsort:"title" %}{{ r.title }}{% endfor %}', extra=rows),
                         'ab')

    def test_other_keys_are_refused(self):
        for key in ('stockrecords.first.price', 'line_set', 'upc', '_state', 'basket_lines.count', 'pk.real'):
            for name in ('dictsort', 'dictsortreversed'):
                with self.subTest(key=key, name=name):
                    source = '{%% for p in products|%s:"%s" %%}{{ p.title }};{%% endfor %%}' % (name, key)
                    self.assertEqual(self.render(source, extra=self.products()), '')
        # Rows of a model that is not traversable can't be sorted by anything.
        Order = get_model('order', 'Order')
        self.assertEqual(self.render('{% for o in products|dictsort:"number" %}x{% endfor %}',
                                     extra={'products': list(Order.objects.all())}), '')
