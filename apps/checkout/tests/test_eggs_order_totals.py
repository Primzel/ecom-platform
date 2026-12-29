"""The eggs checkout and confirmation pages show every money figure, and the rows add up to the total charged."""
import re
from decimal import Decimal as D
from html import unescape
from types import SimpleNamespace
from unittest import mock

from django.template.loader import render_to_string
from django.test import RequestFactory, override_settings
from oscar.core.prices import Price

from apps.catalogue.tests.utils import TenantTestCase


def usd(amount, tax=D('0.00')):
    return Price('USD', D(amount), incl_tax=D(amount) + tax)


def line(title, unit, quantity):
    return SimpleNamespace(
        product=SimpleNamespace(primary_image=SimpleNamespace(is_missing=True), get_absolute_url='/acme-test/',
                                get_title=title, title=title),
        quantity=quantity, price_currency='USD', is_tax_known=True,
        unit_price_incl_tax=D(unit), unit_price_excl_tax=D(unit),
        line_price_incl_tax=D(unit) * quantity, line_price_excl_tax=D(unit) * quantity)


def basket(lines, discount_rows=(), voucher_rows=(), tax_known=True):
    before = sum((l.line_price_incl_tax for l in lines), D('0.00'))
    discounts = sum((d['discount'] for d in list(discount_rows) + list(voucher_rows)), D('0.00'))
    return SimpleNamespace(
        all_lines=lambda: lines, currency='USD', is_tax_known=tax_known, is_empty=not lines, num_lines=len(lines),
        total_incl_tax_excl_discounts=before, total_excl_tax_excl_discounts=before,
        total_incl_tax=before - discounts, total_excl_tax=before - discounts, total_discount=discounts,
        offer_discounts=list(discount_rows), voucher_discounts=list(voucher_rows))


def shipping_method(name, charge, discount=None):
    method = SimpleNamespace(name=name, code='acme-test-ship', is_discounted=discount is not None,
                             discount_name='ACME-TEST free shipping offer')
    method.calculate_excl_discount = lambda basket: usd(charge)
    method.discount = lambda basket: D(discount or '0.00')
    return method


class EggsTemplateTestCase(TenantTestCase):
    def setUp(self):
        super().setUp()
        # {% theme_static %} and {% static %}; the S3 manifest storage has no manifest in tests.
        self.enterContext(override_settings(STORAGES={
            'default': {'BACKEND': 'django.core.files.storage.FileSystemStorage'},
            'staticfiles': {'BACKEND': 'django.contrib.staticfiles.storage.StaticFilesStorage'},
        }))

    def render(self, template, context, path='/checkout/payment-details/'):
        request = RequestFactory().get(path)
        request.basket = context.get('basket') or basket([])
        request.user = mock.MagicMock(is_authenticated=True)
        return render_to_string(template, context, request=request)

    def rows(self, html, attribute='data-summary'):
        """[(row name, visible text)] for each element carrying the attribute, in page order."""
        import html as html_lib
        import re
        found = re.findall(r'{}="([a-z-]+)"[^>]*>(.*?)</(?:span|div|p)>'.format(attribute), html, re.S)
        return [(name, html_lib.unescape(re.sub(r'<[^>]+>|\s+', ' ', text)).strip()) for name, text in found]


class OrderSummaryTests(EggsTemplateTestCase):
    template = 'oscar/checkout/partials/order_summery.html'

    def test_rows_add_up_to_the_order_total(self):
        cart = basket([line('ACME-TEST Widget', '9.99', 2), line('ACME-TEST Gadget', '7.00', 1)],
                      discount_rows=[{'name': 'ACME-TEST 10% off', 'discount': D('2.69')}],
                      voucher_rows=[{'voucher': SimpleNamespace(code='ACMETEST5'), 'discount': D('5.00')}])
        html = self.render(self.template, {
            'basket': cart, 'shipping_method': shipping_method('ACME-TEST Flat', '5.00'),
            'shipping_charge': usd('5.00'), 'order_total': usd('21.79'),
            'surcharges': [SimpleNamespace(surcharge=SimpleNamespace(name='ACME-TEST fee'), price=usd('2.50'))],
        })
        self.assertEqual(self.rows(html), [
            ('line-total', '$19.98'), ('line-total', '$7.00'), ('subtotal', '$26.98'),
            ('discount', '−$2.69'), ('discount', '−$5.00'), ('shipping', '$5.00'), ('surcharge', '$2.50'),
            ('total', '$21.79'), ('tax', 'Includes $0.00 tax'),
        ])
        self.assertIn('ACME-TEST 10% off', html)
        self.assertIn('Promo code ACMETEST5', html)
        self.assertIn('ACME-TEST fee', html)
        self.assertIn('(ACME-TEST Flat)', html)
        self.assertIn('$9.99', html)

    def test_shipping_discount_shows_the_charge_and_the_discount(self):
        cart = basket([line('ACME-TEST Widget', '10.00', 1)])
        html = self.render(self.template, {
            'basket': cart, 'shipping_method': shipping_method('ACME-TEST Flat', '5.00', discount='5.00'),
            'shipping_charge': usd('0.00'), 'order_total': usd('10.00'), 'surcharges': None,
        })
        rows = self.rows(html)
        self.assertIn(('shipping', '$5.00'), rows)
        self.assertIn(('discount', '−$5.00'), rows)
        self.assertIn(('total', '$10.00'), rows)
        self.assertIn('ACME-TEST free shipping offer', html)

    def test_free_shipping_says_free(self):
        html = self.render(self.template, {
            'basket': basket([line('ACME-TEST Widget', '10.00', 1)]),
            'shipping_method': shipping_method('ACME-TEST Free', '0.00'), 'shipping_charge': usd('0.00'),
            'order_total': usd('10.00'),
        })
        self.assertIn(('shipping', 'Free'), self.rows(html))

    def test_tax_is_shown_inside_the_total(self):
        html = self.render(self.template, {
            'basket': basket([line('ACME-TEST Widget', '10.00', 1)]),
            'shipping_method': shipping_method('ACME-TEST Flat', '5.00'), 'shipping_charge': usd('5.00'),
            'order_total': usd('15.00', tax=D('1.20')),
        })
        rows = self.rows(html)
        self.assertIn(('total', '$16.20'), rows)
        self.assertIn(('tax', 'Includes $1.20 tax'), rows)

    def test_unknown_tax_shows_amounts_before_tax_and_says_so(self):
        html = self.render(self.template, {
            'basket': basket([line('ACME-TEST Widget', '10.00', 1)], tax_known=False),
            'shipping_method': shipping_method('ACME-TEST Flat', '5.00'),
            'shipping_charge': Price('USD', D('5.00')), 'order_total': Price('USD', D('15.00')),
        })
        self.assertIn(('total', '$15.00'), self.rows(html))
        self.assertIn('Calculated when you place the order', html)
        self.assertNotIn('data-summary="tax"', html)

    def test_before_a_shipping_method_the_total_so_far_is_the_cart(self):
        html = self.render(self.template, {
            'basket': basket([line('ACME-TEST Widget', '10.00', 2)]),
            'shipping_method': None, 'shipping_charge': None, 'order_total': None,
        }, path='/checkout/shipping-address/')
        rows = self.rows(html)
        self.assertIn(('shipping', 'Next step'), rows)
        self.assertIn(('total', '$20.00'), rows)
        self.assertIn('Total so far', html)


class EmptyCartCurrencyTests(EggsTemplateTestCase):
    def test_an_empty_cart_uses_the_store_currency(self):
        """An empty basket has no currency; Oscar's default (GBP) used to show as £0.00 in a USD store."""
        empty = basket([])
        empty.currency = None
        html = self.render('oscar/partials/mini_basket.html',
                           {'basket': empty, 'setting': SimpleNamespace(currency='USD')}, path='/')
        self.assertIn('$0.00', html)
        self.assertNotIn('£', html)


class PaymentFeeTests(EggsTemplateTestCase):
    def test_fee_is_formatted_as_money(self):
        method = SimpleNamespace(id=7, pk=7, title='ACME-TEST COD + fee', charges=D('2.500'), price_currency='USD',
                                 payment_gateway=SimpleNamespace(slug='cod'))
        html = self.render('oscar/checkout/partials/cod.html', {'payment_method': method})
        self.assertIn('<strong>$2.50</strong>', html)
        self.assertNotIn('USD', html)


class CheckoutNavigationTests(EggsTemplateTestCase):
    def test_review_step_has_a_place_order_button_at_every_width(self):
        html = self.render('oscar/checkout/partials/checkout_form_navigation.html',
                           {'previous_step': 'Payment', 'previous_step_url': '/checkout/payment-details/',
                            'submit_label': 'Place order'})
        self.assertIn('Place order', html)
        self.assertNotIn('d-none d-lg-flex', html)


class OrderConfirmationTests(EggsTemplateTestCase):
    def order(self):
        lines = [SimpleNamespace(id=1, title='ACME-TEST Widget', description='ACME-TEST Widget', quantity=2,
                                 product=None, unit_price_incl_tax=D('9.99'),
                                 line_price_before_discounts_incl_tax=D('19.98'))]
        discounts = [SimpleNamespace(voucher_code='ACMETEST5', offer_name='ACME-TEST voucher', amount=D('5.00'))]
        return SimpleNamespace(
            id=1, status='Pending', date_placed=None,
            number='ACME-TEST-100001', email='acme-test-qa@example.test', currency='USD',
            lines=SimpleNamespace(all=lambda: lines),
            basket_total_before_discounts_incl_tax=D('19.98'), basket_discounts=discounts,
            shipping_method='ACME-TEST Flat', shipping_before_discounts_incl_tax=D('5.00'), shipping_discounts=[],
            surcharges=SimpleNamespace(all=lambda: [SimpleNamespace(name='ACME-TEST fee', incl_tax=D('2.50'))]),
            total_incl_tax=D('22.48'), total_tax=D('0.00'),
            shipping_address=SimpleNamespace(summary='ACME-TEST Buyer, 1 ACME-TEST Street', phone_number=''),
            sources=SimpleNamespace(all=lambda: [SimpleNamespace(source_type=SimpleNamespace(name='ACME-TEST COD'))]))

    def test_confirmation_lists_the_order_and_its_totals(self):
        html = self.render('oscar/checkout/thank_you.html', {'order': self.order()}, path='/checkout/thank-you/')
        self.assertEqual(self.rows(html, 'data-order'), [
            ('number', 'ACME-TEST-100001'), ('line-total', '$19.98'), ('subtotal', '$19.98'),
            ('discount', '−$5.00'), ('shipping', '$5.00'), ('surcharge', '$2.50'), ('total', '$22.48'),
            ('tax', 'Includes $0.00 tax'),
        ])
        for text in ('Promo code ACMETEST5', 'ACME-TEST fee', 'ACME-TEST Buyer, 1 ACME-TEST Street', 'ACME-TEST COD',
                     'ACME-TEST Flat', 'acme-test-qa@example.test'):
            self.assertIn(text, html)
        self.assertIn('data-print-page', html)
        self.assertNotIn('onclick="window.print()"', html)

    def test_account_order_detail_lists_the_same_breakdown_with_fees(self):
        """Oscar's stock page left the payment fee out, so its rows did not add up to the order total."""
        html = self.render('oscar/customer/order/order_detail.html',
                           {'order': self.order(), 'active_tab': 'orders', 'page_title': 'Order #ACME-TEST-100001'},
                           path='/accounts/orders/ACME-TEST-100001/')
        rows = self.rows(html, 'data-order')
        self.assertEqual(rows[-6:], [
            ('subtotal', '$19.98'), ('discount', '−$5.00'), ('shipping', '$5.00'), ('surcharge', '$2.50'),
            ('total', '$22.48'), ('tax', 'Includes $0.00 tax'),
        ])
        self.assertIn(('payment', 'ACME-TEST COD'), rows)
        self.assertIn(('status', 'Pending'), rows)
        self.assertIn('Order #ACME-TEST-100001', html)
        self.assertIn('No longer available', html)  # the line's product was deleted
        # Only the Order History tab is highlighted.
        self.assertEqual(html.count('px-4 py-3 active'), 1)
        self.assertIn('/accounts/orders/" class="nav-link-style d-flex align-items-center px-4 py-3 active"', html)

    def test_phone_toolbar_uses_the_store_currency_for_an_empty_cart(self):
        empty = basket([])
        empty.currency = None
        html = self.render('oscar/checkout/thank_you.html',
                           {'order': self.order(), 'basket': empty, 'setting': SimpleNamespace(currency='USD')},
                           path='/checkout/thank-you/')
        self.assertNotIn('£', html)


class AccountPageTests(EggsTemplateTestCase):
    def test_address_book_shows_each_address_on_one_line_with_its_actions(self):
        address = SimpleNamespace(id=5, summary='ACME-TEST Buyer, 1 ACME-TEST Street', phone_number='+1-555-0100',
                                  is_default_for_shipping=True, is_default_for_billing=False,
                                  country=SimpleNamespace(is_shipping_country=True))
        html = self.render('oscar/customer/address/address_list.html',
                           {'addresses': [address], 'active_tab': 'addresses', 'page_title': 'Address Book'},
                           path='/accounts/addresses/')
        self.assertIn('ACME-TEST Buyer, 1 ACME-TEST Street', html)
        self.assertIn('Default shipping address', html)
        self.assertIn('/accounts/addresses/5/delete/', html)
        self.assertIn('Set as default billing address', html)
        self.assertIn('<h1 class="h3 text-light mb-0">Address Book</h1>', html)

    def test_empty_wish_list_says_so_and_has_light_breadcrumbs(self):
        wishlist = SimpleNamespace(name='ACME-TEST list', key='acmet1')
        form = SimpleNamespace(total_form_count=0)
        html = self.render('oscar/customer/wishlists/wishlists_detail.html',
                           {'wishlist': wishlist, 'form': form, 'active_tab': 'wishlists', 'page_title': 'x'},
                           path='/accounts/wishlists/acmet1/')
        self.assertIn('Your wish list is empty.', html)
        self.assertIn('<h1 class="h3 text-light mb-0">ACME-TEST list</h1>', html)
        self.assertIn('breadcrumb-light eggs-breadcrumbs', html)


class OrderHistoryFilterTests(EggsTemplateTestCase):
    def render_list(self, data=None, orders=()):
        from oscar.apps.customer.forms import OrderSearchForm
        form = OrderSearchForm(data) if data is not None else OrderSearchForm()
        if data is not None:
            form.is_valid()
        return self.render('oscar/customer/order/order_list.html',
                           {'form': form, 'orders': list(orders), 'active_tab': 'orders', 'page_title': 'Order History'},
                           path='/accounts/orders/')

    def order(self):
        from datetime import datetime, timezone as tz
        return SimpleNamespace(number='ACME-TEST-100001', num_items=3, total_incl_tax=D('17.79'), currency='USD',
                               status='Pending', date_placed=datetime(2026, 12, 29, tzinfo=tz.utc))

    def test_filter_uses_native_date_inputs_and_keeps_the_values(self):
        html = self.render_list({'date_from': '2026-12-01', 'date_to': '2026-12-31', 'order_number': ''},
                                [self.order()])
        self.assertIn('type="date" name="date_from" id="id_date_from" value="2026-12-01"', html)
        self.assertIn('type="date" name="date_to" id="id_date_to" value="2026-12-31"', html)
        self.assertNotIn('data-toggle="datetimepicker"', html)  # the plugin Eggs doesn't load
        self.assertIn('$17.79', html)
        self.assertIn('ACME-TEST-100001', html)
        self.assertIn('Reset', html)

    def test_empty_filter_shows_the_form_error(self):
        html = self.render_list({'date_from': '', 'date_to': '', 'order_number': ''}, [self.order()])
        self.assertIn('At least one field is required.', html)

    def test_no_match_and_no_orders_have_their_own_messages(self):
        self.assertIn('No orders match your search.',
                      self.render_list({'date_from': '2025-01-01', 'date_to': '', 'order_number': ''}))
        html = self.render_list()
        self.assertIn("You haven't placed any orders.", html)
        self.assertNotIn('data-order-filter', html)


class AccountMenuNameTests(EggsTemplateTestCase):
    """The account menu header: full name with the email under it, else the email (or username) alone."""

    def header(self, **user):
        from types import SimpleNamespace as NS
        fields = {'is_authenticated': True, 'is_anonymous': False, 'first_name': '', 'last_name': '', 'email': '',
                  'username': ''}
        fields.update({k: v for k, v in user.items() if k != 'full_name'})
        u = NS(**fields)
        u.get_full_name = lambda: user.get('full_name', '')
        html = self.render('oscar/customer/order/order_list.html',
                           {'form': None, 'orders': [], 'active_tab': 'orders', 'user': u},
                           path='/accounts/orders/')
        return {k: unescape(v).strip() for k, v in
                re.findall(r'data-account="(\w+)">([^<]*)<', html)}

    def test_full_name_with_email_below(self):
        self.assertEqual(self.header(full_name='ACME-TEST Shopper', email='acme-test-qa@example.test'),
                         {'name': 'ACME-TEST Shopper', 'email': 'acme-test-qa@example.test'})

    def test_no_name_shows_the_email_once(self):
        self.assertEqual(self.header(email='acme-test-qa@example.test'), {'name': 'acme-test-qa@example.test'})

    def test_no_name_or_email_shows_the_username(self):
        self.assertEqual(self.header(username='acme-test-qa'), {'name': 'acme-test-qa'})


class ProfilePageTests(EggsTemplateTestCase):
    def user(self, full_name=''):
        from datetime import datetime, timezone as tz
        u = SimpleNamespace(is_authenticated=True, is_anonymous=False, email='acme-test-qa@example.test', username='',
                            first_name='', last_name='', date_joined=datetime(2026, 12, 29, tzinfo=tz.utc))
        u.get_full_name = lambda: full_name
        return u

    def render_profile(self, **user):
        return self.render('oscar/customer/profile/profile.html',
                           {'user': self.user(**user), 'profile_fields': [], 'active_tab': 'profile'},
                           path='/accounts/profile/')

    def test_profile_shows_details_and_separates_delete(self):
        html = self.render_profile(full_name='ACME-TEST Shopper')
        self.assertIn('data-profile="name">ACME-TEST Shopper<', html)
        self.assertIn('href="/accounts/profile/edit/"', html)
        self.assertIn('href="/accounts/change-password/"', html)
        delete = html[html.index('data-profile="delete"'):]
        self.assertIn('id="delete_profile" class="btn btn-outline-danger', delete)
        self.assertIn('href="/accounts/profile/delete/"', delete)

    def test_profile_without_a_name_links_to_add_one(self):
        html = self.render_profile()
        self.assertIn('Add your name', html)

    def test_edit_form_marks_invalid_fields(self):
        from oscar.apps.customer.forms import ProfileForm
        form = ProfileForm(user=mock.MagicMock(pk=None), data={'first_name': 'ACME-TEST', 'last_name': 'Shopper',
                                                              'email': 'not-an-email'})
        self.assertFalse(form.is_valid())
        html = self.render('oscar/customer/profile/profile_form.html', {'form': form, 'active_tab': 'profile'},
                           path='/accounts/profile/edit/')
        self.assertRegex(html, r'class="[^"]*form-control is-invalid[^"]*"[^>]*name="email"|name="email"[^>]*class="[^"]*is-invalid')
        self.assertIn('<div class="invalid-feedback d-block">Enter a valid email address.</div>', html)
        self.assertNotIn('error-block', html)
        self.assertIn('id="profile_form"', html)
        self.assertIn('href="/accounts/profile/">Cancel<', html)
        self.assertNotIn('window.history.go(-1)', html)


class AuthPageTests(EggsTemplateTestCase):
    """Sign in, sign up, change password and the forgot-password pages."""

    def anonymous_render(self, template, context, path):
        from django.contrib.auth.models import AnonymousUser
        request = RequestFactory().get(path)
        request.basket = basket([])
        request.user = AnonymousUser()
        return render_to_string(template, context, request=request)

    def login_page(self, login_data=None, registration_data=None, next_url='/basket/'):
        from oscar.apps.customer.forms import EmailAuthenticationForm, EmailUserCreationForm
        initial = {'redirect_url': next_url}
        login = (EmailAuthenticationForm(host='testserver', prefix='login', data=login_data) if login_data
                 else EmailAuthenticationForm(host='testserver', prefix='login', initial=initial))
        registration = (EmailUserCreationForm(host='testserver', prefix='registration', data=registration_data)
                        if registration_data else
                        EmailUserCreationForm(host='testserver', prefix='registration', initial=initial))
        for form in (login, registration):
            if form.is_bound:
                form.is_valid()
        return self.anonymous_render('oscar/customer/login_registration.html',
                                     {'login_form': login, 'registration_form': registration},
                                     '/accounts/login/?next=' + next_url)

    def form_html(self, html, form_id):
        start = html.index('id="%s"' % form_id)
        return html[start:html.index('</form>', start)]

    def test_both_forms_carry_the_return_address(self):
        html = self.login_page()
        self.assertIn('name="login-redirect_url" value="/basket/"', self.form_html(html, 'login_form'))
        self.assertIn('name="registration-redirect_url" value="/basket/"', self.form_html(html, 'register_form'))

    def test_sign_in_has_labels_and_password_manager_hints_and_no_demo_controls(self):
        html = self.login_page()
        login = self.form_html(html, 'login_form')
        self.assertIn('autocomplete="email"', login)
        self.assertIn('autocomplete="current-password"', login)
        self.assertIn('for="id_login-username"', login)
        self.assertIn('href="/password-reset/"', login)
        page = html[html.index('class="container py-4'):]
        self.assertNotIn('social-btn', page)
        self.assertNotIn('Remember me', page)

    def test_failed_sign_in_keeps_the_email_and_shows_the_error(self):
        from unittest import mock as m
        with m.patch('django.contrib.auth.forms.authenticate', return_value=None):
            html = self.login_page(login_data={'login-username': 'acme-test-nobody@example.test',
                                               'login-password': 'acme-test-wrong', 'login-redirect_url': '/basket/'})
        login = self.form_html(html, 'login_form')
        self.assertIn('class="alert alert-danger font-size-sm" role="alert" data-auth="login-error"', login)
        self.assertNotIn('font-size: 10px', html)
        self.assertIn('value="acme-test-nobody@example.test"', login)
        self.assertNotIn('acme-test-wrong', html)
        self.assertIn('name="login-redirect_url" value="/basket/"', login)

    def test_sign_up_errors_mark_only_the_failing_fields(self):
        html = self.login_page(registration_data={'registration-email': 'acme-test-new@example.test',
                                                  'registration-password1': 'AcmeTest-pass-1',
                                                  'registration-password2': 'AcmeTest-pass-2'})
        register = self.form_html(html, 'register_form')
        self.assertNotIn('was-validated', register)
        self.assertIn("The two password fields didn", register)
        email_input = re.search(r'<input[^>]*name="registration-email"[^>]*>', register).group(0)
        self.assertNotIn('is-invalid', email_input)
        confirm_input = re.search(r'<input[^>]*name="registration-password2"[^>]*>', register).group(0)
        self.assertIn('is-invalid', confirm_input)
        self.assertIn('autocomplete="new-password"', confirm_input)

    def test_header_popup_returns_to_the_page_and_has_no_discarded_fields(self):
        html = self.login_page()
        popup = html[html.index('id="signin-signup"'):html.index('id="quick-view"')]
        self.assertIn('name="login-redirect_url" value="/accounts/login/?next=/basket/"', popup)
        self.assertIn('name="registration-redirect_url"', popup)
        self.assertNotIn('su-name', popup)  # the "Full name" input that had no name and was never saved
        self.assertNotIn('Remember me', popup)
        self.assertNotIn('autocomplete="off"', popup)

    def test_forgot_password_shows_errors_and_says_it_sends_a_link(self):
        from django.contrib.auth.forms import PasswordResetForm
        form = PasswordResetForm(data={'email': 'not-an-email'})
        form.is_valid()
        html = self.anonymous_render('oscar/registration/password_reset_form.html', {'form': form}, '/password-reset/')
        self.assertIn('value="not-an-email"', html)
        self.assertIn('<div class="invalid-feedback d-block">Enter a valid email address.</div>', html)
        self.assertIn('link to reset your password', html)
        self.assertNotIn('temporary code', html)

    def test_new_password_page_and_expired_link(self):
        from django.contrib.auth.forms import SetPasswordForm
        form = SetPasswordForm(user=mock.MagicMock(), data={'new_password1': 'AcmeTest-1', 'new_password2': 'AcmeTest-2'})
        form.is_valid()
        html = self.anonymous_render('oscar/registration/password_reset_confirm.html',
                                     {'form': form, 'validlink': True}, '/password-reset/confirm/x/set-password/')
        self.assertIn('password-toggle', html)
        self.assertIn('autocomplete="new-password"', html)
        self.assertIn("The two password fields didn", html)
        expired = self.anonymous_render('oscar/registration/password_reset_confirm.html',
                                        {'form': None, 'validlink': False}, '/password-reset/confirm/x/y/')
        self.assertIn('data-auth="invalid-link"', expired)
        self.assertIn('href="/password-reset/"', expired)

    def test_change_password_page(self):
        from django.contrib.auth.forms import PasswordChangeForm
        user = mock.MagicMock()
        user.check_password.return_value = False
        form = PasswordChangeForm(user=user, data={'old_password': 'x', 'new_password1': '', 'new_password2': ''})
        form.is_valid()
        html = self.render('oscar/customer/profile/change_password_form.html', {'form': form, 'active_tab': 'profile'},
                           path='/accounts/change-password/')
        self.assertIn('id="change_password_form"', html)
        self.assertIn('autocomplete="current-password"', html)
        self.assertIn('href="/accounts/profile/">Cancel<', html)
        self.assertNotIn('window.history.go(-1)', html)
        self.assertGreaterEqual(html.count('invalid-feedback d-block'), 2)


class NotificationAndAlertPageTests(EggsTemplateTestCase):
    def notification(self, pk, subject, read=True, location='Inbox'):
        from datetime import datetime, timezone as tz
        return SimpleNamespace(pk=pk, id=pk, subject=subject, body='ACME-TEST body', is_read=read, location=location,
                               sender=None, date_sent=datetime(2026, 12, 29, tzinfo=tz.utc))

    def render_inbox(self, notifications, list_type='inbox'):
        return self.render('oscar/communication/notifications/list.html',
                           {'notifications': notifications, 'list_type': list_type, 'active_tab': 'notifications'},
                           path='/accounts/notifications/inbox/')

    def test_each_row_has_its_own_archive_and_delete_form(self):
        html = self.render_inbox([self.notification(7, 'ACME-TEST shipped', read=False),
                                  self.notification(8, 'ACME-TEST welcome')])
        for pk in (7, 8):
            for action in ('archive', 'delete'):
                form = re.search(r'<form id="notification-%s-%s"[^>]*>(.*?)</form>' % (action, pk), html, re.S)
                self.assertIsNotNone(form, (action, pk))
                self.assertIn('action="/accounts/notifications/update/"', form.group(0))
                self.assertIn('name="selected_notification" value="%s"' % pk, form.group(1))
                self.assertIn('name="action" value="%s"' % action, form.group(1))
                self.assertIn('form="notification-%s-%s"' % (action, pk), html)
        self.assertEqual(html.count('data-notification-unread'), 1)
        self.assertNotIn('fa-envelope', html)
        self.assertNotIn('data-behaviours', html)

    def test_archive_tab_has_no_archive_actions_and_empty_states_say_so(self):
        html = self.render_inbox([self.notification(9, 'ACME-TEST old', location='Archive')], list_type='archive')
        self.assertNotIn('notification-archive-9', html)
        self.assertIn('notification-delete-9', html)
        self.assertIn("You're all caught up.", self.render_inbox([]))
        self.assertIn('No archived notifications.', self.render_inbox([], list_type='archive'))

    def test_alerts_show_status_and_only_cancellable_ones_have_cancel(self):
        from datetime import datetime, timezone as tz
        product = SimpleNamespace(is_public=True, get_title=lambda: 'ACME-TEST Widget',
                                  get_absolute_url=lambda: '/catalogue/acme-test-widget_1/')
        alerts = [SimpleNamespace(pk=1, product=product, status='Active', can_be_cancelled=True,
                                  date_created=datetime(2026, 12, 29, tzinfo=tz.utc)),
                  SimpleNamespace(pk=2, product=product, status='Cancelled', can_be_cancelled=False,
                                  get_status_display=lambda: 'Cancelled',
                                  date_created=datetime(2026, 12, 29, tzinfo=tz.utc))]
        html = self.render('oscar/customer/alerts/alert_list.html', {'alerts': alerts, 'active_tab': 'alerts'},
                           path='/accounts/alerts/')
        self.assertIn('badge badge-success', html)
        self.assertEqual(html.count('Cancel alert'), 1)
        self.assertIn('href="/accounts/alerts/cancel/1/?next=/accounts/alerts/"', html)
        self.assertIn('href="/catalogue/acme-test-widget_1/"', html)
        empty = self.render('oscar/customer/alerts/alert_list.html', {'alerts': [], 'active_tab': 'alerts'},
                            path='/accounts/alerts/')
        self.assertIn('data-alerts="empty"', empty)
