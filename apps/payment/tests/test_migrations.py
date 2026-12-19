import importlib

from django.db import connection
from django.db.migrations.loader import MigrationLoader

from apps.dashboard.configurable_menu.tests.utils import TenantTestCase
from apps.payment import crypto
from apps.payment.models import PaymentMethod
from primzel.payment_gateways.models import AvailablePaymentGateway

MIGRATION = importlib.import_module('apps.payment.migrations.0013_encrypt_paymentmethod_secrets')


class EncryptMigrationTests(TenantTestCase):
    """Runs 0013's functions against the historical model, whose secret fields are plain TextFields."""

    def setUp(self):
        state = MigrationLoader(connection).project_state(('payment', '0013_encrypt_paymentmethod_secrets'))
        self.Historical = state.apps.get_model('payment', 'PaymentMethod')
        self.state_apps = state.apps
        gateway, _ = AvailablePaymentGateway.objects.get_or_create(
            slug='cod', defaults={'name': 'COD', 'is_active': True})
        self.method = PaymentMethod.objects.create(title='ACME-TEST COD', payment_gateway=gateway,
                                                  publishable_key='ACME-TEST-pub', secret_key='placeholder')
        # Put plain values back, as they are before the migration.
        self.Historical.objects.filter(pk=self.method.pk).update(secret_key='sk_test_FAKE_plain',
                                                                 signing_secret_key=None)

    def stored(self):
        return self.Historical.objects.get(pk=self.method.pk)

    def test_forward_encrypts_and_is_repeatable(self):
        MIGRATION.encrypt_secrets(self.state_apps, None)
        first = self.stored().secret_key
        self.assertTrue(first.startswith(crypto.PREFIX))
        self.assertIsNone(self.stored().signing_secret_key)
        self.assertEqual(PaymentMethod.objects.get(pk=self.method.pk).secret_key, 'sk_test_FAKE_plain')
        MIGRATION.encrypt_secrets(self.state_apps, None)
        self.assertEqual(self.stored().secret_key, first)

    def test_reverse_decrypts(self):
        MIGRATION.encrypt_secrets(self.state_apps, None)
        MIGRATION.decrypt_secrets(self.state_apps, None)
        self.assertEqual(self.stored().secret_key, 'sk_test_FAKE_plain')
