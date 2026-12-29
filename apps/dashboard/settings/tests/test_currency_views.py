"""Store currency endpoints and the Settings page card. All data is obviously fake (ACME-TEST, example.test)."""
from django.urls import reverse
from django_tenants.test.client import TenantClient

from apps.dashboard.dashboard_payment.tests.utils import make_method
from apps.dashboard.settings.models import Setting
from apps.dashboard.settings.tests.test_currency import make_stockrecord
from apps.dashboard.settings.tests.test_currency_service import make_admin
from apps.dashboard.settings.tests.test_views import NS, ViewTestCase
from apps.dashboard.settings.tests.utils import make_setting, make_user


class CurrencyViewTests(ViewTestCase):
    def setUp(self):
        super().setUp()
        make_setting(currency='USD')
        make_stockrecord('USD')
        self.method = make_method('easypaisa', price_currency='USD', currency_factory=100, is_active=True)
        self.admin = make_admin()

    def version(self):
        return Setting.current().version

    def preview(self, code):
        return self.client.get(reverse(NS + 'store-settings-currency-preview'), {'code': code})

    def test_superuser_previews_then_changes(self):
        self.client.force_login(self.admin)
        response = self.preview('EUR')
        self.assertEqual(response.status_code, 200)
        self.assertEqual(response.json()['deactivated'], [{'id': self.method.pk, 'title': self.method.title}])
        self.assertEqual(Setting.current().currency, 'USD')

        response = self.post_json('store-settings-currency', {'code': 'EUR', 'version': self.version()})
        self.assertEqual(response.status_code, 200)
        body = response.json()
        self.assertEqual(body['currency'], 'EUR')
        self.assertEqual(body['version'], self.version())
        self.assertEqual(body['summary']['deactivated'], [self.method.pk])
        self.assertEqual(Setting.current().currency, 'EUR')

    def test_staff_who_are_not_superusers_get_403(self):
        self.client.force_login(self.staff)
        self.assertEqual(self.preview('EUR').status_code, 403)
        response = self.post_json('store-settings-currency', {'code': 'EUR', 'version': self.version()})
        self.assertEqual(response.status_code, 403)
        self.assertEqual(Setting.current().currency, 'USD')

    def test_non_staff_and_anonymous_are_denied(self):
        customer = make_user('acme-test-customer')
        customer.is_superuser = True  # a superuser flag without staff still gets nothing
        customer.save()
        for client_user in (customer, None):
            client = TenantClient(self.tenant)
            if client_user:
                client.force_login(client_user)
            with self.subTest(user=getattr(client_user, 'username', 'anonymous')):
                self.assertIn(client.get(reverse(NS + 'store-settings-currency-preview'),
                                         {'code': 'EUR'}).status_code, (302, 403))
                response = self.post_json('store-settings-currency', {'code': 'EUR', 'version': self.version()},
                                          client=client)
                self.assertIn(response.status_code, (302, 403))
        self.assertEqual(Setting.current().currency, 'USD')

    def test_invalid_code_is_400(self):
        self.client.force_login(self.admin)
        self.assertEqual(self.preview('XYZ').status_code, 400)
        response = self.post_json('store-settings-currency', {'code': 'XYZ', 'version': self.version()})
        self.assertEqual(response.status_code, 400)
        self.assertIn('currency', response.json()['errors'])

    def test_stale_version_is_409(self):
        self.client.force_login(self.admin)
        response = self.post_json('store-settings-currency', {'code': 'EUR', 'version': '2000-01-01T00:00:00'})
        self.assertEqual(response.status_code, 409)
        self.assertEqual(Setting.current().currency, 'USD')

    def test_data_view_reports_currency_and_permission(self):
        for user, allowed in ((self.admin, True), (self.staff, False)):
            self.client.force_login(user)
            with self.subTest(user=user.username):
                data = self.client.get(reverse(NS + 'store-settings-data')).json()
                self.assertEqual(data['currency'], 'USD')
                self.assertIs(data['can_change_currency'], allowed)

    def test_page_shows_the_currency_select_to_superusers_only(self):
        self.client.force_login(self.admin)
        page = self.client.get(reverse(NS + 'store-settings')).content.decode()
        self.assertIn('data-role="currency-select"', page)
        self.assertIn('<option value="EUR">', page)
        self.client.force_login(self.staff)
        page = self.client.get(reverse(NS + 'store-settings')).content.decode()
        self.assertNotIn('data-role="currency-select"', page)
        self.assertIn('data-role="currency-readonly"', page)
