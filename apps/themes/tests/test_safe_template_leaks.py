"""Task 13b fix round 1: a store template may neither walk from catalogue objects into other customers' rows (model
traversal allow-list) nor print an object whose __str__ is not known safe (printable allow-list), including through
filters and printing tags. Probes reproduce the review findings on real (synthetic) rows; positive renders cover the
eggs and fixture store theme patterns.

All data is obviously fake (ACME-TEST / ACME-OTHER).
"""
import datetime
from decimal import Decimal
from pathlib import Path
from types import SimpleNamespace

from django.conf import settings
from django.contrib.auth.models import AnonymousUser
from django.db import connection
from django.template import Context, Template
from django.test.utils import CaptureQueriesContext
from oscar.core.loading import get_model

from apps.themes import safe_template
from apps.themes.tests.test_safe_template import django_engine, request_render
from apps.themes.tests.test_safe_template_owned import AddressRows

OTHER_ORDER_NUMBER = 'ACME-TEST-900002'
MY_ORDER_NUMBER = 'ACME-TEST-900001'
VOUCHER_CODE = 'ACMEOTHERCODE9'
LEAK_MARKERS = ('ACME-OTHER', 'AC9 9OT', '2025550199', OTHER_ORDER_NUMBER, VOUCHER_CODE, 'acme-test-other',
                '12.34', 'Pending')


def make_order(number, user, address_line, country, product, stockrecord, partner, title):
    ShippingAddress = get_model('order', 'ShippingAddress')
    Order = get_model('order', 'Order')
    Line = get_model('order', 'Line')
    address = ShippingAddress.objects.create(first_name='Ada' if 'TEST' in address_line else 'Bo',
                                             last_name=address_line.split()[1], line1=address_line,
                                             postcode='AC1 1ME' if 'TEST' in address_line else 'AC9 9OT',
                                             phone_number='+12025550123' if 'TEST' in address_line
                                             else '+12025550199', country=country)
    order = Order.objects.create(number=number, user=user, currency='GBP', total_incl_tax=Decimal('12.34'),
                                 total_excl_tax=Decimal('12.34'), shipping_address=address, status='Pending')
    Line.objects.create(order=order, partner=partner, partner_name='ACME-TEST Partner',
                        partner_sku='ACME-TEST-SKU-001', stockrecord=stockrecord, product=product, title=title,
                        quantity=1, num_allocated=0, line_price_incl_tax=Decimal('12.34'),
                        line_price_excl_tax=Decimal('12.34'),
                        line_price_before_discounts_incl_tax=Decimal('12.34'),
                        line_price_before_discounts_excl_tax=Decimal('12.34'))
    return order


class LeakRows(AddressRows):
    def setUp(self):
        super().setUp()
        from django.utils import timezone
        Partner = get_model('partner', 'Partner')
        StockRecord = get_model('partner', 'StockRecord')
        Basket = get_model('basket', 'Basket')
        BasketLine = get_model('basket', 'Line')
        Range = get_model('offer', 'Range')
        Condition = get_model('offer', 'Condition')
        Benefit = get_model('offer', 'Benefit')
        ConditionalOffer = get_model('offer', 'ConditionalOffer')
        Voucher = get_model('voucher', 'Voucher')
        ProductReview = get_model('reviews', 'ProductReview')
        self.partner = Partner.objects.create(name='ACME-TEST Partner')
        self.stockrecord = StockRecord.objects.create(product=self.product, partner=self.partner,
                                                      partner_sku='ACME-TEST-SKU-001', price=Decimal('5.00'),
                                                      num_in_stock=7)
        self.other_order = make_order(OTHER_ORDER_NUMBER, self.other, '9 ACME-OTHER Road', self.country,
                                      self.product, self.stockrecord, self.partner, 'ACME-OTHER Secret Line')
        self.my_order = make_order(MY_ORDER_NUMBER, self.me, '1 ACME-TEST Street', self.country,
                                   self.product, self.stockrecord, self.partner, 'ACME-TEST My Line')
        self.other_basket = Basket.objects.create(owner=self.other)
        BasketLine.objects.create(basket=self.other_basket, product=self.product, stockrecord=self.stockrecord,
                                  quantity=3, line_reference='acme-other-line')
        self.my_basket = Basket.objects.create(owner=self.me)
        BasketLine.objects.create(basket=self.my_basket, product=self.product, stockrecord=self.stockrecord,
                                  quantity=2, line_reference='acme-test-line')
        product_range = Range.objects.create(name='ACME-TEST Range')
        product_range.included_products.add(self.product)
        condition = Condition.objects.create(type=Condition.COUNT, value=1, range=product_range)
        benefit = Benefit.objects.create(type=Benefit.PERCENTAGE, value=10, range=product_range)
        self.offer = ConditionalOffer.objects.create(name='ACME-TEST Offer', slug='acme-test-offer-leak',
                                                     condition=condition, benefit=benefit)
        now = timezone.now()
        self.voucher = Voucher.objects.create(name='ACME-TEST Voucher', code=VOUCHER_CODE, start_datetime=now,
                                              end_datetime=now + datetime.timedelta(days=1))
        self.voucher.offers.add(self.offer)
        ProductReview.objects.create(product=self.product, user=None, name='ACME-OTHER Pending',
                                     email='acme-other-pending@example.test', score=1, title='ACME-OTHER pending',
                                     body='ACME-OTHER pending body', status=ProductReview.FOR_MODERATION)

    def assert_no_leak(self, rendered):
        for marker in LEAK_MARKERS:
            self.assertNotIn(marker, rendered)


class TraversalProbeTests(LeakRows):
    """Each review probe, as an anonymous visitor and as a logged-in shopper: renders empty."""

    PROBES = (
        '{{ product.line_set.first.order.shipping_address }}',
        '{{ product.line_set.first.order.shipping_address.line1 }}',
        '{{ product.line_set.first.order.number }}|{{ product.line_set.first.order.total_incl_tax }}|'
        '{{ product.line_set.first.order.status }}|{{ product.line_set.first.title }}|'
        '{{ product.line_set.first.order.payment_events.count }}|{{ product.line_set.count }}',
        '{{ product.stockrecords.first.line_set.first.order.number }}',
        '{{ product.stockrecords.first.basket_lines.first.basket }}',
        '{{ product.stockrecords.first.cost_price }}|{{ product.stockrecords.first.num_in_stock }}',
        '{{ product.stockrecords.first.partner.users.first }}',
        '{{ product.basket_lines.first.basket }}|{{ product.basket_lines.first.basket.lines.count }}|'
        '{{ product.basket_lines.first.basket.owner }}|{{ product.basket_lines.first.quantity }}',
        '{{ product.includes.first.benefit_set.first.offers.first.vouchers.first.code }}',
        '{{ product.includes.first.name }}|{{ product.excludes.count }}',
        '{{ product.alerts.first }}|{{ product.productalert_set.first }}|{{ product.userproductview_set.first }}|'
        '{{ product.wishlists_lines.first }}',
        '{% for r in product.reviews.all %}{{ r.body }}|{{ r.name }}|{{ r.email }}|{{ r.user }}{% endfor %}',
        '{{ product.reviews.all|join:"," }}',
    )

    def test_probes_render_nothing(self):
        for user in (AnonymousUser(), None):
            for source in self.PROBES:
                with self.subTest(source=source, anonymous=user is not None):
                    rendered = self.render(source, user=user)
                    self.assert_no_leak(rendered)
                    self.assertNotIn('ACME-TEST My Line', rendered)
                    self.assertNotIn(MY_ORDER_NUMBER, rendered)

    def test_country_reverse_relations_are_refused(self):
        extra = {'addresses': self.view_addresses()}
        for source in ('{{ addresses.0.country.useraddress_set.first }}',
                       '{% for a in addresses.0.country.useraddress_set.all %}{{ a }}|{{ a.line1 }}{% endfor %}',
                       '{{ addresses.0.country.shippingaddress_set.first }}'):
            with self.subTest(source=source):
                rendered = self.render(source, extra=extra)
                self.assert_no_leak(rendered)
                self.assertEqual(rendered.strip('|'), '')

    def test_voucher_code_is_never_reachable(self):
        self.assertEqual(self.render('{% for v in products %}{{ v.code }}|{{ v.offers.first }}|{{ v.applications.count }}'
                                     '{% endfor %}', extra={'products': [self.voucher]}), '||')

    def test_unknown_models_refuse_every_lookup(self):
        Order = get_model('order', 'Order')
        rendered = self.render('{% for o in products %}{{ o.number }}|{{ o.total_incl_tax }}|{{ o.status }}{% endfor %}',
                               extra={'products': Order.objects.filter(pk=self.other_order.pk)})
        self.assertEqual(rendered, '||')


class PrintableProbeTests(LeakRows):
    """Printing an object whose __str__ is not known safe renders empty, through {{ }}, filters and printing tags."""

    def foreign_first(self):
        return [self.foreign, self.mine]

    def test_foreign_address_never_prints(self):
        UserAddress = get_model('address', 'UserAddress')
        crafted = self.foreign_first()
        for source, addresses in (
                ('{{ addresses.0 }}', crafted), ('{{ addresses|first }}', crafted),
                ('{{ addresses|join:"," }}', crafted), ('{{ addresses|slice:":1" }}', crafted),
                ('{{ addresses|slice:":2" }}', crafted), ('{{ addresses }}', crafted),
                ('{{ addresses.first }}', UserAddress.objects.filter(user=self.other)),
                ('{{ addresses.0|stringformat:"s" }}', crafted), ('{{ addresses.0|lower }}', crafted),
                ('{{ "x"|add:addresses.0 }}', crafted), ('{{ addresses.0|default:"none" }}', crafted),
                ('{% firstof addresses.0 %}', crafted), ('{% cycle addresses.0 "x" %}', crafted),
                ('{% blocktrans with a=addresses.0 %}[{{ a }}]{% endblocktrans %}', crafted),
                ('{% with a=addresses.0 %}{% blocktrans %}[{{ a }}]{% endblocktrans %}{% endwith %}', crafted),
                ('{% for a in addresses %}{% blocktrans %}[{{ a }}]{% endblocktrans %}{% endfor %}', [self.foreign]),
                ('{% for a in addresses %}[{{ a }}]{% endfor %}', [self.foreign])):
            with self.subTest(source=source):
                rendered = self.render('{% load i18n %}' + source, extra={'addresses': addresses})
                self.assert_no_leak(rendered)

    def test_the_shoppers_own_address_prints_and_a_foreign_one_beside_it_does_not(self):
        rendered = self.render('{% for a in addresses %}[{{ a }}]{% endfor %}',
                               extra={'addresses': self.foreign_first()})
        self.assert_no_leak(rendered)
        self.assertIn('1 ACME-TEST Street', rendered)
        self.assertTrue(rendered.startswith('[]'), rendered)

    def test_unknown_objects_never_print(self):
        extra = {'products': [SimpleNamespace(secret='ACME-OTHER')], 'order': SimpleNamespace(number='ACME-OTHER')}
        for source in ('{{ products.0 }}', '{{ products }}', '{{ order }}', '{{ products|first }}',
                       '{% firstof products.0 %}', '{{ request }}', '{{ products.0|safe }}'):
            with self.subTest(source=source):
                self.assertEqual(self.render(source, extra=extra), '')

    def test_another_customers_order_and_basket_never_print(self):
        Order = get_model('order', 'Order')
        Basket = get_model('basket', 'Basket')
        extra = {'products': [Order.objects.get(pk=self.other_order.pk), Basket.objects.get(pk=self.other_basket.pk),
                              self.other_order.shipping_address]}
        for source in ('{% for x in products %}[{{ x }}]{% endfor %}', '{{ products|join:"," }}'):
            with self.subTest(source=source):
                rendered = self.render(source, extra=extra)
                self.assert_no_leak(rendered)
                self.assertNotIn('#', rendered.replace('[]', ''))

    def test_printable_and_structural_lists_are_explicit(self):
        self.assertIn(('address', 'Country'), safe_template.PRINTABLE_MODELS)
        for key in (('order', 'Order'), ('basket', 'Basket'), ('address', 'UserAddress')):
            self.assertNotIn(key, safe_template.PRINTABLE_MODELS)
        traversal = {key for key, _names, _predicate in safe_template.MODEL_TRAVERSAL}
        for key in (('order', 'Order'), ('order', 'Line'), ('basket', 'Basket'), ('basket', 'Line'),
                    ('order', 'PaymentEvent'), ('voucher', 'VoucherApplication')):
            self.assertNotIn(key, traversal)
        names = {key: names for key, names, _predicate in safe_template.MODEL_TRAVERSAL}
        self.assertNotIn('code', names[('voucher', 'Voucher')])
        for name in ('line_set', 'basket_lines', 'includes', 'excludes', 'wishlists_lines', 'alerts'):
            self.assertNotIn(name, names[('catalogue', 'Product')])
        self.assertNotIn('user', names[('reviews', 'ProductReview')])
        self.assertNotIn('email', names[('reviews', 'ProductReview')])


class StorefrontStillRendersTests(LeakRows):
    """The eggs / fixture store theme patterns render their visible content with realistic contexts."""

    PRODUCT_PAGE = (
        '{{ product.get_title }}|{{ product.title }}|{{ product.slug }}|{{ product.id }}|{{ product.pk }}|'
        '{{ product.get_absolute_url }}|{{ product.is_parent }}|{{ product.has_options }}|'
        '{{ product.get_product_class.name }}|{{ product.description|default:"-" }}|{{ product.rating|default:"-" }}|'
        '{{ product.reviews.count }}|{% for r in product.reviews.all %}{% if r.pk %}<{{ r.title }}:{{ r.score }}>'
        '{% endif %}{% endfor %}|{{ product.stockrecords.first.partner.name }}|{{ product.stockrecords.first.price }}|'
        '{% with image=product.primary_image %}{{ image.is_missing }}{% endwith %}|'
        '{% for av in product.attribute_values.all %}{{ av.attribute.name }}{% endfor %}|{{ product }}|'
        '{{ category.name }}|{{ category.get_absolute_url }}|{{ category }}'
    )

    def product_context(self):
        from apps.dashboard.configurable_menu.tests.utils import make_category
        return {'category': make_category('ACME-TEST Category')}

    def test_product_and_catalogue_patterns(self):
        rendered = self.render(self.PRODUCT_PAGE, user=AnonymousUser(), extra=self.product_context())
        for text in ('ACME-TEST Product|ACME-TEST Product|', '|ACME-TEST Class|', '|ACME-TEST Partner|5.00|',
                     '|ACME-TEST Product|ACME-TEST Category|'):
            self.assertIn(text, rendered)
        self.assertIn(self.product.get_absolute_url(), rendered)
        self.assertTrue(rendered.endswith('|ACME-TEST Category'), rendered)
        self.assert_no_leak(rendered)

    def test_the_guard_adds_no_queries(self):
        Product = get_model('catalogue', 'Product')
        category = self.product_context()['category']

        def fresh():  # a new product instance per render, so cached properties don't hide queries
            values = dict(self.context(AnonymousUser()), category=category,
                          product=Product.objects.get(pk=self.product.pk))
            values['user']._setup()
            return values

        platform_context, store_context = fresh(), fresh()
        with CaptureQueriesContext(connection) as platform:
            Template(self.PRODUCT_PAGE, engine=django_engine()).render(Context(platform_context))
        with CaptureQueriesContext(connection) as store:
            request_render(self.PRODUCT_PAGE, store_context, self.request)
        self.assertLessEqual(len(store), len(platform))

    def test_basket_patterns_for_the_shoppers_basket(self):
        source = ('{{ request.basket.num_lines }}|{% for line in request.basket.all_lines %}{{ line.quantity }}x'
                  '{{ line.product.title }}|{{ line.product.get_absolute_url }}|{{ line }}{% endfor %}|'
                  '{% for line in basket.lines.all %}{{ line.quantity }}{% endfor %}|{{ basket.is_empty }}')
        values = self.context()
        self.request.basket = self.my_basket
        values['basket'] = self.my_basket
        rendered = request_render(source, values, self.request)
        self.assertIn('2xACME-TEST Product|', rendered)
        self.assertTrue(rendered.endswith('|2|False'), rendered)
        self.assertNotIn('3x', rendered)

    def test_thank_you_patterns_for_the_shoppers_order(self):
        source = ('{{ order.number }}|{{ order }}|{% for line in order.lines.all %}{{ line.title }}x{{ line.quantity }}|'
                  '{{ line.product.title }}{% endfor %}|{% with shipping_address=order.shipping_address %}'
                  '{{ shipping_address.summary }}|{{ shipping_address.phone_number }}|{{ shipping_address }}'
                  '{% endwith %}|{{ order.total_incl_tax }}')
        for user in (None, AnonymousUser()):  # the view's order is trusted for a guest checkout too
            with self.subTest(anonymous=user is not None):
                rendered = self.render(source, user=user, extra={'order': self.my_order})
                self.assertIn(MY_ORDER_NUMBER, rendered)
                self.assertIn('ACME-TEST My Linex1|ACME-TEST Product', rendered)
                self.assertIn('1 ACME-TEST Street', rendered)
                self.assertIn('2025550123', rendered)
                self.assertNotIn('ACME-OTHER', rendered)

    def test_eggs_footer_renders(self):
        Setting = get_model('settings', 'Setting')
        setting = Setting(store_name='ACME-TEST Store', store_phone_number='+1-555-0100',
                          store_from_email='acme-test-store@example.test')
        footer = {'show_contact': True, 'features': [{'icon': 'rocket', 'title': 'ACME-TEST fast', 'text': 'x'}],
                  'social': [], 'copyright_text': '', 'show_account_links': False, 'show_payment_methods': False}
        source = (Path(settings.BASE_DIR) / 'themes' / 'eggs' / 'templates' / 'oscar' / 'partials'
                  / 'footer.html').read_text()
        rendered = self.render(source, extra={'setting': setting, 'footer': footer})
        for text in ('ACME-TEST fast', '+1-555-0100', 'acme-test-store@example.test', 'ACME-TEST Store. All rights'):
            self.assertIn(text, rendered)

    def test_eggs_flatpage_content_renders(self):
        FlatPage = get_model('flatpages', 'FlatPage')
        page = FlatPage(url='/acme-test/', title='ACME-TEST Page', content='ACME-TEST body')
        rendered = self.render('{{ flatpage.title }}|{{ flatpage.content }}|{{ flatpage }}', extra={'flatpage': page})
        self.assertEqual(rendered, 'ACME-TEST Page|ACME-TEST body|/acme-test/ -- ACME-TEST Page')

    def test_fixture_store_theme_detail_page(self):
        source = '{{ product.title|default:"ACME-TEST" }}{% for related in products %}[{{ related.title }}]{% endfor %}'
        rendered = self.render(source, extra={'products': [self.product]})
        self.assertEqual(rendered, 'ACME-TEST Product[ACME-TEST Product]')

    def test_the_eggs_shipping_address_page_keeps_working(self):
        from apps.themes.tests.test_safe_template_owned import eggs_saved_addresses_section
        rendered = self.render(eggs_saved_addresses_section(), extra={'addresses': self.view_addresses()})
        self.assertIn('1 ACME-TEST Street', rendered)
        self.assertIn('value="%d"' % self.mine.id, rendered)

