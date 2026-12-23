from django.urls import reverse
from django_tenants.test.client import TenantClient

from apps.dashboard.settings.models import FooterSettings
from apps.dashboard.settings.tests.test_views import NS, ViewTestCase
from apps.dashboard.settings.tests.utils import make_user


class FooterAccessTests(ViewTestCase):
    def test_non_staff_and_partner_dashboard_users_are_denied(self):
        for user in (make_user('acme-test-customer'), make_user('acme-test-partner', partner_dashboard=True)):
            self.client.force_login(user)
            for name in ('store-settings-footer', 'store-settings-footer-data'):
                with self.subTest(user=user.username, get=name):
                    self.assertEqual(self.client.get(reverse(NS + name)).status_code, 403)
            self.assertEqual(self.post_json('store-settings-footer', {'version': None}).status_code, 403)
        self.assertFalse(FooterSettings.objects.exists())

    def test_csrf_is_enforced(self):
        client = TenantClient(self.tenant, enforce_csrf_checks=True)
        client.force_login(self.staff)
        response = self.post_json('store-settings-footer', {'version': None}, client=client)
        self.assertEqual(response.status_code, 403)
        self.assertFalse(FooterSettings.objects.exists())


class FooterPageTests(ViewTestCase):
    def setUp(self):
        super().setUp()
        self.client.force_login(self.staff)

    def test_page_lists_icons_networks_and_the_menu_link(self):
        page = self.client.get(reverse(NS + 'store-settings-footer'))
        self.assertContains(page, 'id="footer-settings-config"')
        self.assertContains(page, 'name="social_linkedin"')
        self.assertContains(page, '<option value="security-check">')
        self.assertContains(page, reverse('dashboard:configurable_menu:menu-list'))
        self.assertContains(page, 'Shown publicly in the storefront footer.')

    def test_page_loads_the_stylesheet_that_lets_hidden_beat_d_flex(self):
        # Without it the conflict banner (.d-flex) shows on every load, despite its hidden attribute.
        page = self.client.get(reverse(NS + 'store-settings-footer'))
        self.assertContains(page, 'settings/footer-settings.css')
        self.assertContains(page, 'id="footer-settings" class="footer-settings"')

    def test_data_save_conflict_and_errors(self):
        data = self.client.get(reverse(NS + 'store-settings-footer-data')).json()
        self.assertIsNone(data['version'])
        saved = self.post_json('store-settings-footer', {
            'version': None, 'features': [{'icon': 'delivery', 'title': 'ACME-TEST', 'text': ''}]})
        self.assertEqual(saved.status_code, 200)
        self.assertEqual(saved.json()['features'][0]['title'], 'ACME-TEST')
        self.assertEqual(self.post_json('store-settings-footer', {'version': None}).status_code, 409)
        bad = self.post_json('store-settings-footer', {'version': saved.json()['version'],
                                                       'social_links': {'x': 'http://example.test/'}})
        self.assertEqual(bad.status_code, 400)
        self.assertIn('social_links', bad.json()['errors'])
