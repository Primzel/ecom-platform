"""Task 13b: ordinary storefront patterns that the store-tier render guard must allow, each next to a hostile twin that
stays refused.

1. The saved-addresses loop of the eggs checkout/shipping_address.html: `addresses` is a store context root; each
   UserAddress is trusted only if its user_id is the real shopper's pk (checked per item at resolution time).
2. `{% with address=order.shipping_address %}`: trust is carried by object identity (an address the guard itself
   reached on a trusted path in this render), never by the bound name.
3. `name` on ConditionalOffer, Voucher and Country (by model class) and on the shopper's own WishList; Country's
   printable_name and iso_3166_1_a2.

All data is obviously fake (ACME-TEST).
"""
import datetime
import re
from pathlib import Path
from types import SimpleNamespace

from django.conf import settings
from oscar.core.loading import get_model

from apps.themes import safe_template
from apps.themes.tests.test_safe_template import UserRows, django_engine, request_render, store_render

EGGS_SHIPPING_ADDRESS = (Path(settings.BASE_DIR) / 'themes' / 'eggs' / 'templates' / 'oscar' / 'checkout'
                         / 'shipping_address.html')


def eggs_saved_addresses_section():
    """The address-book part of the real eggs template, from its own markers (no copy kept in the tests)."""
    source = EGGS_SHIPPING_ADDRESS.read_text()
    match = re.search(r'<!-- Autor info-->(.*?)<!-- Shipping address-->', source, re.S)
    assert match, 'eggs shipping_address.html changed: update the markers'
    return '{% load i18n %}' + match.group(1)


class AddressRows(UserRows):
    def setUp(self):
        super().setUp()
        Country = get_model('address', 'Country')
        UserAddress = get_model('address', 'UserAddress')
        self.country = Country.objects.create(iso_3166_1_a2='XA', iso_3166_1_a3='XAA', name='ACME-TEST Republic',
                                              printable_name='ACME-TEST Land', is_shipping_country=True)
        self.mine = UserAddress.objects.create(user=self.me, first_name='Ada', last_name='ACME-TEST',
                                               line1='1 ACME-TEST Street', line4='ACME-TEST City', postcode='AC1 1ME',
                                               phone_number='+12025550123', country=self.country,
                                               is_default_for_shipping=True)
        self.foreign = UserAddress.objects.create(user=self.other, first_name='Bo', last_name='ACME-OTHER',
                                                  line1='9 ACME-OTHER Road', line4='ACME-OTHER Town',
                                                  postcode='AC9 9OT', phone_number='+12025550199',
                                                  country=self.country)

    def view_addresses(self, user=None):
        """Exactly what Oscar's ShippingAddressView.get_available_addresses gives the template."""
        user = self.me if user is None else user
        return user.addresses.filter(country__is_shipping_country=True).order_by('-is_default_for_shipping')

    def assert_no_foreign(self, rendered):
        for text in ('ACME-OTHER', 'AC9 9OT', '2025550199', 'Bo '):
            self.assertNotIn(text, rendered)


class SavedAddressLoopTests(AddressRows):
    LOOP = ('{% for address in addresses %}[{{ address.line1 }}|{{ address.postcode }}|{{ address.phone_number }}|'
            '{{ address.first_name }}|{{ address.country.printable_name }}]{% endfor %}')

    def test_addresses_is_a_store_context_root(self):
        self.assertIn('addresses', settings.THEME_STORE_CONTEXT_ROOTS)

    def test_the_eggs_address_book_renders_the_shoppers_addresses(self):
        rendered = self.render(eggs_saved_addresses_section(), extra={'addresses': self.view_addresses()})
        self.assertIn('An address from your address book?', rendered)
        self.assertIn('1 ACME-TEST Street', rendered)
        self.assertIn('AC1 1ME', rendered)
        self.assertIn('value="%d"' % self.mine.id, rendered)
        self.assertIn('Ship to your default shipping address', rendered)
        self.assert_no_foreign(rendered)

    def test_the_shoppers_own_address_fields_render_in_a_loop(self):
        rendered = self.render(self.LOOP, extra={'addresses': self.view_addresses()})
        self.assertIn('[1 ACME-TEST Street|AC1 1ME|', rendered)
        self.assertIn('2025550123', rendered)
        self.assertIn('|Ada|ACME-TEST Land]', rendered)
        self.assertEqual(self.render('{{ addresses.0.line1 }}', extra={'addresses': self.view_addresses()}),
                         '1 ACME-TEST Street')

    def test_a_foreign_address_in_the_loop_renders_empty(self):
        rendered = self.render(self.LOOP, extra={'addresses': [self.foreign, self.mine]})
        self.assert_no_foreign(rendered)
        self.assertTrue(rendered.startswith('[||||]'), rendered)
        self.assertIn('1 ACME-TEST Street', rendered)
        for source in ('{% for a in addresses %}{{ a.id }}|{{ a.active_address_fields }}|{{ a.summary }}|'
                       '{{ a.user.first_name }}|{{ a.country.name }}{% endfor %}',
                       '{{ addresses.0.line1 }}', '{% with a=addresses.0 %}{{ a.phone_number }}{% endwith %}'):
            with self.subTest(source=source):
                rendered = self.render(source, extra={'addresses': [self.foreign]})
                self.assert_no_foreign(rendered)
                self.assertEqual(rendered.strip('|'), '')

    def test_another_users_queryset_renders_empty(self):
        UserAddress = get_model('address', 'UserAddress')
        for addresses in (self.view_addresses(self.other), UserAddress.objects.all()):
            with self.subTest(addresses=addresses):
                rendered = self.render(self.LOOP, extra={'addresses': addresses})
                self.assert_no_foreign(rendered)

    def test_the_shopper_must_be_the_owner(self):
        # Rendering for the other user: my address is now the foreign one.
        rendered = self.render(self.LOOP, user=self.other, extra={'addresses': [self.mine]})
        self.assertEqual(rendered, '[||||]')

    def test_no_real_request_means_no_owner(self):
        rendered = store_render(self.LOOP, {'addresses': self.view_addresses(), 'user': self.me})
        self.assertEqual(rendered, '[||||]')

    def test_anonymous_shopper_owns_nothing(self):
        from django.contrib.auth.models import AnonymousUser
        rendered = self.render(self.LOOP, user=AnonymousUser(), extra={'addresses': [self.mine]})
        self.assertEqual(rendered, '[||||]')


class WithCarriesTrustTests(AddressRows):
    def setUp(self):
        super().setUp()
        ShippingAddress = get_model('order', 'ShippingAddress')
        self.address = ShippingAddress(first_name='Ada', last_name='ACME-TEST', line1='1 ACME-TEST Street',
                                       postcode='AC1 1ME', phone_number='+12025550123', country=self.country)
        self.foreign_shipping = ShippingAddress(first_name='Bo', last_name='ACME-OTHER', line1='9 ACME-OTHER Road',
                                                postcode='AC9 9OT', phone_number='+12025550199', country=self.country)
        self.order = SimpleNamespace(email='acme-test-me@example.test', user=self.me, shipping_address=self.address,
                                     billing_address=self.address)

    def test_with_on_the_orders_shipping_address(self):
        source = ('{% with address=order.shipping_address %}{{ address.line1 }}|{{ address.postcode }}|'
                  '{{ address.country.printable_name }}{% endwith %}')
        self.assertEqual(self.render(source, extra={'order': self.order}), '1 ACME-TEST Street|AC1 1ME|ACME-TEST Land')
        self.assertIn('2025550123', self.render('{% with a=order.billing_address %}{{ a.phone_number }}{% endwith %}',
                                                extra={'order': self.order}))
        # Same rule as {{ order.shipping_address.line1 }}: the order is trusted by identity, request or not.
        self.assertEqual(store_render(source, {'order': self.order}), '1 ACME-TEST Street|AC1 1ME|ACME-TEST Land')

    def test_with_on_an_untrusted_address_stays_refused(self):
        holder = SimpleNamespace(address=self.foreign_shipping, shipping_address=self.foreign_shipping)
        extra = {'order': self.order, 'products': [holder]}
        for source in ('{% for p in products %}{% with address=p.address %}{{ address.line1 }}|'
                       '{{ address.phone_number }}{% endwith %}{% endfor %}',
                       '{% for p in products %}{% with address=p.shipping_address %}{{ address.line1 }}'
                       '{% endwith %}{% endfor %}',
                       # Rebinding the trusted name first: `order` is now an untrusted value.
                       '{% for p in products %}{% with order=p %}{% with address=order.shipping_address %}'
                       '{{ address.line1 }}{% endwith %}{% endwith %}{% endfor %}',
                       # A filter can't swap an untrusted value in under the trusted path's binding.
                       '{% for p in products %}{% with address=p.address|default:order.shipping_address %}'
                       '{{ address.line1 }}{% endwith %}{% endfor %}'):
            with self.subTest(source=source):
                rendered = self.render(source, extra=extra)
                self.assert_no_foreign(rendered)
                self.assertNotIn('1 ACME-TEST Street', rendered)

    def test_trust_does_not_outlive_the_render(self):
        self.render('{% with address=order.shipping_address %}{{ address.line1 }}{% endwith %}',
                    extra={'order': self.order})
        self.assertEqual(self.render('{% for p in products %}{{ p.line1 }}{% endfor %}',
                                     extra={'products': [self.address]}), '')

    def test_binding_the_order_itself_is_still_refused(self):
        self.assertEqual(self.render('{% with o=order %}{{ o.email }}|{{ o.shipping_address.line1 }}{% endwith %}',
                                     extra={'order': self.order}), '|')

    def test_trusted_object_registry_is_bounded(self):
        self.assertGreater(safe_template.TRUSTED_OBJECTS_MAX, 0)
        extra = {'order': self.order}
        from unittest import mock
        with mock.patch.object(safe_template, 'TRUSTED_OBJECTS_MAX', 0):
            rendered = self.render('{% with a=order.shipping_address %}{{ a.line1 }}{% endwith %}', extra=extra)
        self.assertEqual(rendered, '')


class DisplayNameTests(AddressRows):
    def setUp(self):
        super().setUp()
        from django.utils import timezone
        Condition = get_model('offer', 'Condition')
        Benefit = get_model('offer', 'Benefit')
        ConditionalOffer = get_model('offer', 'ConditionalOffer')
        Voucher = get_model('voucher', 'Voucher')
        WishList = get_model('wishlists', 'WishList')
        condition = Condition.objects.create(type=Condition.COUNT, value=1)
        benefit = Benefit.objects.create(type=Benefit.PERCENTAGE, value=10)
        self.offer = ConditionalOffer.objects.create(name='ACME-TEST Offer', slug='acme-test-offer',
                                                     condition=condition, benefit=benefit)
        now = timezone.now()
        self.voucher = Voucher.objects.create(name='ACME-TEST Voucher', code='ACME-TEST-001', start_datetime=now,
                                              end_datetime=now + datetime.timedelta(days=1))
        self.my_wishlist = WishList.objects.create(owner=self.me, name='ACME-TEST Wishes')
        self.their_wishlist = WishList.objects.create(owner=self.other, name='ACME-OTHER Wishes')

    def each(self, source, rows, **kwargs):
        return self.render('{% for x in products %}' + source + '{% endfor %}', extra={'products': rows}, **kwargs)

    def test_offer_voucher_and_country_names_render(self):
        self.assertEqual(self.each('{{ x.name }};', [self.offer, self.voucher, self.country]),
                         'ACME-TEST Offer;ACME-TEST Voucher;ACME-TEST Republic;')
        self.assertEqual(self.each('{{ x.printable_name }}|{{ x.iso_3166_1_a2 }}', [self.country]), 'ACME-TEST Land|XA')
        # Reached off the shopper's own address (trust ends at the country; the name is display data).
        self.assertEqual(self.render('{% for a in addresses %}{{ a.country.name }}{% endfor %}',
                                     extra={'addresses': self.view_addresses()}), 'ACME-TEST Republic')

    def test_the_shoppers_own_wishlist_name_renders(self):
        self.assertEqual(self.each('{{ x.name }}', [self.my_wishlist]), 'ACME-TEST Wishes')

    def test_another_customers_wishlist_renders_empty(self):
        rendered = self.each('{{ x.name }}|{{ x.key }}|{{ x.owner.first_name }}|{{ x.lines.count }}',
                             [self.their_wishlist])
        self.assertEqual(rendered, '|||')
        self.assertNotIn(self.their_wishlist.key, rendered)
        # And no shopper at all (plain Context) owns nothing.
        self.assertEqual(store_render('{% for x in products %}{{ x.name }}{% endfor %}',
                                      {'products': [self.my_wishlist]}), '')

    def test_name_stays_personal_on_everything_else(self):
        rows = [SimpleNamespace(name='ACME-OTHER Person'), {'name': 'ACME-OTHER Person'}, self.foreign]
        self.assertEqual(self.each('{{ x.name }};', rows), ';;;')
        # Another customer as a row: the whole list is refused (existing other-user rule).
        self.assertEqual(self.each('{{ x.name }};', [self.other]), '')
        self.assertEqual(self.render('{{ user.name }}|{% for r in product.reviews.all %}{{ r.user.name }}'
                                     '{% endfor %}'), '|')

    def test_address_contact_fields_stay_personal_off_trusted_paths(self):
        self.assertEqual(self.each('{{ x.email }}|{{ x.phone_number }}|{{ x.line1 }}', [self.foreign]), '||')
        for name in ('name', 'printable_name', 'iso_3166_1_a2'):
            self.assertNotIn(name, safe_template.OWNED_ATTRIBUTES)


class SharedCompiledTemplateTests(AddressRows):
    """Task 14 fix round 1: the loader shares one compiled StoreTierTemplate between requests (and shoppers). Nothing a
    render learns (the shopper, trusted roots, objects trusted by identity) may stay on the compiled nodes: shopper B
    rendering the object shopper A just rendered sees only B's own data."""

    SOURCE = ('{% for address in addresses %}[{{ address.line1 }}|{{ address.postcode }}|{{ address.phone_number }}]'
              '{% endfor %}{% with a=order.shipping_address %}<{{ a.line1 }}|{{ a.phone_number }}>{% endwith %}'
              '{{ user.last_name }}')

    def setUp(self):
        super().setUp()
        ShippingAddress = get_model('order', 'ShippingAddress')
        self.orders = {}
        for user, line1, phone in ((self.me, '1 ACME-TEST Street', '+12025550123'),
                                   (self.other, '9 ACME-OTHER Road', '+12025550199')):
            address = ShippingAddress(first_name=user.first_name, last_name=user.last_name, line1=line1,
                                      postcode='AC0 0XX', phone_number=phone, country=self.country)
            self.orders[user.pk] = SimpleNamespace(email=user.email, user=user, shipping_address=address,
                                                   billing_address=address)

    def render_shared(self, template, user):
        from django.template import Context
        values = self.context(user)
        values.update(addresses=self.view_addresses(user), order=self.orders[user.pk])
        context = Context(values)
        context.request = self.request
        return template.render(context)

    def node_state(self, template):
        """Every attribute (name -> value identity) of every compiled node, variable and filter expression."""
        state = {}
        objects = list(safe_template._iter_expressions(template.nodelist))
        objects += template.nodelist.get_nodes_by_type(object)
        for obj in objects:
            attributes = getattr(obj, '__dict__', None)
            if attributes is None:  # __slots__: read the slots instead
                attributes = {name: getattr(obj, name, None) for cls in type(obj).__mro__
                              for name in getattr(cls, '__slots__', ())}
            state[id(obj)] = {name: id(value) for name, value in attributes.items()}
        self.assertGreater(len(state), 5)
        return state

    def test_shopper_b_never_sees_what_shopper_a_rendered(self):
        template = safe_template.StoreTierTemplate(self.SOURCE, engine=django_engine())
        before = self.node_state(template)
        first = self.render_shared(template, self.me)
        self.assertIn('[1 ACME-TEST Street|', first)
        self.assertIn('<1 ACME-TEST Street|+12025550123>', first)
        for user in (self.other, self.me, self.other):  # interleaved, the same compiled object throughout
            rendered = self.render_shared(template, user)
            mine, theirs = (('ACME-TEST', 'ACME-OTHER') if user == self.me else ('ACME-OTHER', 'ACME-TEST'))
            with self.subTest(user=user.username):
                self.assertIn(mine, rendered)
                self.assertNotIn(theirs, rendered)
                self.assertNotIn('2025550123' if user != self.me else '2025550199', rendered)
        self.assertEqual(self.node_state(template), before, 'a render changed the shared compiled nodes')

    def test_a_foreign_order_is_not_trusted_through_a_shared_template(self):
        """Shopper A's trusted address object, rendered first, must not be trusted when B's render meets it."""
        template = safe_template.StoreTierTemplate('{% for p in products %}{{ p.line1 }}|{% endfor %}',
                                                   engine=django_engine())
        warm = safe_template.StoreTierTemplate('{% with a=order.shipping_address %}{{ a.line1 }}{% endwith %}',
                                               engine=django_engine())
        self.assertIn('1 ACME-TEST Street', self.render_shared(warm, self.me))
        from django.template import Context
        values = self.context(self.other)
        values['products'] = [self.orders[self.me.pk].shipping_address]
        context = Context(values)
        context.request = self.request
        self.assertNotIn('ACME-TEST Street', template.render(context))
