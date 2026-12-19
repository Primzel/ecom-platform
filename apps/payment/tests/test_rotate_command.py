from io import StringIO

from cryptography.fernet import Fernet
from django.core.management import call_command
from django.db.models import TextField
from django.db.models.functions import Cast
from django.test import override_settings

from apps.dashboard.configurable_menu.tests.utils import TenantTestCase
from apps.payment.management.commands.rotate_payment_secrets import rotate_current_schema
from apps.payment.models import PaymentMethod
from primzel.payment_gateways.models import AvailablePaymentGateway

OLD = Fernet.generate_key().decode('ascii')
NEW = Fernet.generate_key().decode('ascii')


def raw(pk):
    return PaymentMethod.objects.filter(pk=pk).annotate(raw=Cast('secret_key', TextField())).values_list(
        'raw', flat=True)[0]


class RotateTests(TenantTestCase):
    def setUp(self):
        self.enterContext(override_settings(PAYMENT_SECRET_KEYS=[OLD]))
        gateway, _ = AvailablePaymentGateway.objects.get_or_create(
            slug='cod', defaults={'name': 'COD', 'is_active': True})
        self.method = PaymentMethod.objects.create(title='ACME-TEST COD', payment_gateway=gateway,
                                                  publishable_key='ACME-TEST-pub', secret_key='sk_test_FAKE_rot')

    def test_dry_run_counts_and_changes_nothing(self):
        before = raw(self.method.pk)
        with override_settings(PAYMENT_SECRET_KEYS=[NEW, OLD]):
            result = rotate_current_schema(dry_run=True)
        self.assertEqual(result, {'rows': 1, 'plain': 0, 'rewritten': 0})
        self.assertEqual(raw(self.method.pk), before)

    def test_rotation_moves_to_the_first_key(self):
        with override_settings(PAYMENT_SECRET_KEYS=[NEW, OLD]):
            result = rotate_current_schema(dry_run=False)
        self.assertEqual(result['rewritten'], 1)
        with override_settings(PAYMENT_SECRET_KEYS=[NEW]):
            self.assertEqual(PaymentMethod.objects.get(pk=self.method.pk).secret_key, 'sk_test_FAKE_rot')

    def test_command_output_has_counts_only(self):
        out = StringIO()
        with override_settings(PAYMENT_SECRET_KEYS=[NEW, OLD]):
            call_command('rotate_payment_secrets', '--dry-run', stdout=out)
        self.assertIn('rows=1', out.getvalue())
        self.assertNotIn('sk_test_FAKE_rot', out.getvalue())
