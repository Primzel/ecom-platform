from io import StringIO
from unittest import mock

from cryptography.fernet import Fernet
from django.core.management import CommandError, call_command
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


class RotateAuditAndFailureTests(TenantTestCase):
    def setUp(self):
        self.enterContext(override_settings(PAYMENT_SECRET_KEYS=[OLD]))
        gateway, _ = AvailablePaymentGateway.objects.get_or_create(
            slug='cod', defaults={'name': 'COD', 'is_active': True})
        self.method = PaymentMethod.objects.create(title='ACME-TEST COD', payment_gateway=gateway,
                                                  publishable_key='ACME-TEST-pub', secret_key='sk_test_FAKE_aud')

    def test_one_audit_line_per_schema_with_counts_only(self):
        with override_settings(PAYMENT_SECRET_KEYS=[NEW, OLD]), self.assertLogs('primzel.audit', 'INFO') as logs:
            call_command('rotate_payment_secrets', '--dry-run', stdout=StringIO())
        lines = [line for line in logs.output if 'action=payment_secrets_rotate' in line]
        mine = [line for line in lines if 'schema={} '.format(self.tenant.schema_name) in line]
        self.assertEqual(len(mine), 1)
        for expected in ('rows=1', 'plain=0', 'rewritten=0', 'dry_run=True'):
            self.assertIn(expected, mine[0])
        self.assertNotIn('sk_test_FAKE_aud', ''.join(logs.output))

    def test_failure_is_reported_per_schema_and_exits_non_zero(self):
        # Under a key the stored value was not encrypted with, decryption fails in every schema.
        err = StringIO()
        with override_settings(PAYMENT_SECRET_KEYS=[NEW]), self.assertLogs('primzel.audit', 'WARNING') as logs:
            with self.assertRaises(CommandError):
                call_command('rotate_payment_secrets', stdout=StringIO(), stderr=err)
        self.assertIn('schema={} error=SecretDecryptionError'.format(self.tenant.schema_name), err.getvalue())
        self.assertNotIn('sk_test_FAKE_aud', err.getvalue() + ''.join(logs.output))
        self.assertIn('outcome=error', ''.join(logs.output))
        # The failed schema was rolled back untouched: still readable under the original key.
        with override_settings(PAYMENT_SECRET_KEYS=[OLD]):
            self.assertEqual(PaymentMethod.objects.get(pk=self.method.pk).secret_key, 'sk_test_FAKE_aud')

    def test_one_failing_schema_does_not_stop_the_others(self):
        calls = []

        def fake(dry_run):
            from django.db import connection
            calls.append(connection.schema_name)
            if connection.schema_name == self.tenant.schema_name:
                raise RuntimeError('boom sk_test_FAKE_leak')
            return {'rows': 0, 'plain': 0, 'rewritten': 0}

        err = StringIO()
        with mock.patch('apps.payment.management.commands.rotate_payment_secrets.rotate_current_schema', fake):
            with self.assertRaises(CommandError):
                call_command('rotate_payment_secrets', stdout=StringIO(), stderr=err)
        self.assertIn('error=RuntimeError', err.getvalue())
        self.assertNotIn('sk_test_FAKE_leak', err.getvalue())
        self.assertEqual(calls, sorted(calls))
