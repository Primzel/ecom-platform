from django.contrib.auth.models import Permission
from django.db.models import TextField
from django.db.models.functions import Cast

from apps.dashboard.configurable_menu.tests.utils import TenantTestCase
from apps.payment import crypto
from apps.payment.models import PaymentMethod
from primzel.payment_gateways.models import AvailablePaymentGateway

SECRET = 'sk_test_FAKE_0000abcd'
SIGNING = 'whsec_test_FAKE_0000wxyz'


def raw(pk, field):
    """The stored value, read without the field's decryption."""
    return PaymentMethod.objects.filter(pk=pk).annotate(raw=Cast(field, TextField())).values_list('raw', flat=True)[0]


class EncryptedSecretTests(TenantTestCase):
    def setUp(self):
        gateway, _ = AvailablePaymentGateway.objects.get_or_create(
            slug='stripe', defaults={'name': 'Stripe', 'is_active': True})
        self.method = PaymentMethod.objects.create(
            title='ACME-TEST Stripe', payment_gateway=gateway, publishable_key='pk_test_FAKE_0000',
            secret_key=SECRET, signing_secret_key=SIGNING)

    def test_values_are_stored_encrypted(self):
        for field, value in (('secret_key', SECRET), ('signing_secret_key', SIGNING)):
            with self.subTest(field=field):
                stored = raw(self.method.pk, field)
                self.assertTrue(stored.startswith(crypto.PREFIX))
                self.assertNotIn(value, stored)

    def test_values_read_back_plain(self):
        method = PaymentMethod.objects.get(pk=self.method.pk)
        self.assertEqual(method.secret_key, SECRET)
        self.assertEqual(method.signing_secret_key, SIGNING)

    def test_publishable_key_stays_plain(self):
        self.assertEqual(raw(self.method.pk, 'publishable_key'), 'pk_test_FAKE_0000')

    def test_empty_signing_secret_stays_null(self):
        self.method.signing_secret_key = None
        self.method.save()
        self.assertIsNone(raw(self.method.pk, 'signing_secret_key'))

    def test_view_permission_exists(self):
        self.assertTrue(Permission.objects.filter(
            content_type__app_label='payment', codename='view_payments_dashboard').exists())


class DumpLoadRoundTripTests(TenantTestCase):
    def setUp(self):
        gateway, _ = AvailablePaymentGateway.objects.get_or_create(
            slug='stripe', defaults={'name': 'Stripe', 'is_active': True})
        self.method = PaymentMethod.objects.create(
            title='ACME-TEST Dump', payment_gateway=gateway, publishable_key='pk_test_FAKE_0000',
            secret_key=SECRET, signing_secret_key=SIGNING)

    def test_serialized_output_has_no_cleartext_and_round_trips(self):
        from django.core import serializers
        data = serializers.serialize('json', PaymentMethod.objects.filter(pk=self.method.pk))
        self.assertNotIn(SECRET, data)
        self.assertNotIn(SIGNING, data)
        self.assertIn(crypto.PREFIX, data)
        PaymentMethod.objects.filter(pk=self.method.pk).delete()
        for obj in serializers.deserialize('json', data):
            obj.save()
        restored = PaymentMethod.objects.get(pk=self.method.pk)
        self.assertEqual((restored.secret_key, restored.signing_secret_key), (SECRET, SIGNING))
        self.assertEqual(raw(self.method.pk, 'secret_key')[:len(crypto.PREFIX)], crypto.PREFIX)
        self.assertNotIn(crypto.PREFIX + crypto.PREFIX, raw(self.method.pk, 'secret_key'))
