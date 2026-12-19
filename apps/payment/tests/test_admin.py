from django.contrib import admin

from apps.dashboard.configurable_menu.tests.utils import TenantTestCase
from apps.payment.models import PaymentMethod


class PaymentMethodAdminTests(TenantTestCase):
    def test_admin_is_read_only_and_hides_secrets(self):
        model_admin = admin.site._registry[PaymentMethod]
        self.assertIn('secret_key', model_admin.exclude)
        self.assertIn('signing_secret_key', model_admin.exclude)
        self.assertFalse(model_admin.has_add_permission(None))
        self.assertFalse(model_admin.has_change_permission(None))
        self.assertFalse(model_admin.has_delete_permission(None))
