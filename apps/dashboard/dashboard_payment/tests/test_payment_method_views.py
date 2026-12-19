from django.urls import reverse
from django_tenants.test.client import TenantClient

from apps.dashboard.dashboard_payment.tests.utils import (CHANGE_PERM, VIEW_PERM, TenantTestCase, grant, make_gateway,
                                                          make_method, make_user)
from apps.payment.models import PaymentMethod

NS = 'dashboard:dashboard_payment:'
FORM = {'title': 'ACME-TEST Card', 'publishable_key': 'pk_test_FAKE_1111', 'secret_key': 'sk_test_FAKE_1111wxyz',
        'signing_secret_key': '', 'price_currency': 'GBP', 'currency_factory': '100', 'charges': '0'}


class PaymentMethodViewTests(TenantTestCase):
    def setUp(self):
        super().setUp()
        self.client = TenantClient(self.tenant)
        self.method = make_method('cod', signing_secret_key='whsec_test_FAKE_9999')
        self.editor = grant(make_user('acme-test-editor', staff=True), CHANGE_PERM)

    def urls(self):
        pk = self.method.pk
        return ([reverse(NS + 'payment-method-list'), reverse(NS + 'payment-method-create'),
                 reverse(NS + 'payment-method-update', args=(pk,))],
                [reverse(NS + 'payment-method-toggle', args=(pk,))])

    def test_denied_without_change_permission(self):
        gets, posts = self.urls()
        users = (make_user('acme-test-staff', staff=True),
                 grant(make_user('acme-test-viewer', staff=True), VIEW_PERM),
                 grant(make_user('acme-test-customer'), CHANGE_PERM))
        for user in users:
            self.client.force_login(user)
            for url in gets:
                with self.subTest(user=user.username, url=url):
                    self.assertEqual(self.client.get(url).status_code, 403)
            for url in posts:
                with self.subTest(user=user.username, url=url):
                    self.assertEqual(self.client.post(url, {'active': '1'}).status_code, 403)

    def test_anonymous_is_sent_to_login(self):
        for url in self.urls()[0]:
            with self.subTest(url=url):
                self.assertEqual(self.client.get(url).status_code, 302)

    def test_list_never_shows_secrets(self):
        self.client.force_login(self.editor)
        response = self.client.get(reverse(NS + 'payment-method-list'))
        self.assertContains(response, 'ACME-TEST cod')
        self.assertNotContains(response, 'sk_test_FAKE_0000abcd')
        self.assertNotContains(response, 'whsec_test_FAKE_9999')

    def test_edit_page_never_shows_secrets(self):
        self.client.force_login(self.editor)
        response = self.client.get(reverse(NS + 'payment-method-update', args=(self.method.pk,)))
        self.assertEqual(response.status_code, 200)
        self.assertNotContains(response, 'sk_test_FAKE_0000abcd')
        self.assertNotContains(response, 'whsec_test_FAKE_9999')

    def test_create(self):
        self.client.force_login(self.editor)
        gateway = make_gateway('stripe')
        response = self.client.post(reverse(NS + 'payment-method-create'), dict(FORM, payment_gateway=gateway.pk))
        self.assertRedirects(response, reverse(NS + 'payment-method-list'), fetch_redirect_response=False)
        method = PaymentMethod.objects.get(title='ACME-TEST Card')
        self.assertEqual(method.secret_key, 'sk_test_FAKE_1111wxyz')
        self.assertFalse(method.is_active)

    def test_invalid_form_does_not_echo_secret(self):
        self.client.force_login(self.editor)
        gateway = make_gateway('stripe')
        response = self.client.post(reverse(NS + 'payment-method-create'),
                                    dict(FORM, payment_gateway=gateway.pk, charges='-1'))
        self.assertEqual(response.status_code, 200)
        self.assertNotContains(response, 'sk_test_FAKE_1111wxyz')

    def test_toggle(self):
        self.client.force_login(self.editor)
        url = reverse(NS + 'payment-method-toggle', args=(self.method.pk,))
        self.assertEqual(self.client.get(url).status_code, 405)
        self.client.post(url, {'active': '1'})
        self.method.refresh_from_db()
        self.assertTrue(self.method.is_active)
        self.client.post(url, {'active': '0'})
        self.method.refresh_from_db()
        self.assertFalse(self.method.is_active)

    def test_toggle_unknown_id_is_404(self):
        self.client.force_login(self.editor)
        self.assertEqual(self.client.post(reverse(NS + 'payment-method-toggle', args=(999999,)),
                                          {'active': '1'}).status_code, 404)

    def test_toggle_needs_csrf(self):
        client = TenantClient(self.tenant, enforce_csrf_checks=True)
        client.force_login(self.editor)
        url = reverse(NS + 'payment-method-toggle', args=(self.method.pk,))
        self.assertEqual(client.post(url, {'active': '1'}).status_code, 403)

    def test_old_crud_urls_are_gone(self):
        self.client.force_login(make_user('acme-test-super', staff=True))
        for path in ('bankcards/', 'sources/', 'source-types/', 'transactions/', 'payment-gateways/'):
            with self.subTest(path=path):
                self.assertEqual(self.client.get('/dashboard/payment/' + path).status_code, 404)
