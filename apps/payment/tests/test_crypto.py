from cryptography.fernet import Fernet
from django.core.checks.registry import registry
from django.core.exceptions import ImproperlyConfigured
from django.test import SimpleTestCase, override_settings

from apps.payment import crypto

KEY_A = Fernet.generate_key().decode('ascii')
KEY_B = Fernet.generate_key().decode('ascii')
SECRET = 'sk_test_FAKE_0000abcd'


@override_settings(PAYMENT_SECRET_KEYS=[KEY_A])
class CryptoTests(SimpleTestCase):
    def test_round_trip(self):
        token = crypto.encrypt(SECRET)
        self.assertTrue(token.startswith(crypto.PREFIX))
        self.assertNotIn(SECRET, token)
        self.assertEqual(crypto.decrypt(token), SECRET)

    def test_empty_values_pass_through(self):
        for value in (None, ''):
            with self.subTest(value=value):
                self.assertEqual(crypto.encrypt(value), value)
                self.assertEqual(crypto.decrypt(value), value)

    def test_encryption_is_not_deterministic(self):
        self.assertNotEqual(crypto.encrypt(SECRET), crypto.encrypt(SECRET))

    def test_plain_stored_value_is_refused(self):
        with self.assertRaises(crypto.SecretDecryptionError) as ctx:
            crypto.decrypt(SECRET)
        self.assertNotIn(SECRET, str(ctx.exception))

    def test_wrong_key_is_refused_without_echoing(self):
        token = crypto.encrypt(SECRET)
        with override_settings(PAYMENT_SECRET_KEYS=[KEY_B]):
            with self.assertRaises(crypto.SecretDecryptionError) as ctx:
                crypto.decrypt(token)
        self.assertNotIn(token, str(ctx.exception))
        self.assertNotIn(SECRET, str(ctx.exception))

    def test_rotation_old_key_still_decrypts(self):
        old_token = crypto.encrypt(SECRET)
        with override_settings(PAYMENT_SECRET_KEYS=[KEY_B, KEY_A]):
            self.assertEqual(crypto.decrypt(old_token), SECRET)
            new_token = crypto.encrypt(SECRET)
        with override_settings(PAYMENT_SECRET_KEYS=[KEY_B]):
            self.assertEqual(crypto.decrypt(new_token), SECRET)

    def test_is_encrypted(self):
        self.assertTrue(crypto.is_encrypted(crypto.encrypt(SECRET)))
        self.assertFalse(crypto.is_encrypted(SECRET))
        self.assertFalse(crypto.is_encrypted(None))


class KeyConfigTests(SimpleTestCase):
    def test_missing_keys_fail_closed(self):
        with override_settings(PAYMENT_SECRET_KEYS=[]):
            with self.assertRaises(ImproperlyConfigured):
                crypto.encrypt(SECRET)
            with self.assertRaises(ImproperlyConfigured):
                crypto.decrypt(crypto.PREFIX + 'x')

    def test_invalid_key_fails_closed(self):
        with override_settings(PAYMENT_SECRET_KEYS=['not-a-fernet-key']):
            with self.assertRaises(ImproperlyConfigured) as ctx:
                crypto.encrypt(SECRET)
        self.assertNotIn('not-a-fernet-key', str(ctx.exception))

    def test_system_check(self):
        with override_settings(PAYMENT_SECRET_KEYS=[]):
            errors = crypto.check_payment_secret_keys(None)
        self.assertEqual([e.id for e in errors], ['payment.E001'])
        with override_settings(PAYMENT_SECRET_KEYS=[KEY_A]):
            self.assertEqual(crypto.check_payment_secret_keys(None), [])


@override_settings(PAYMENT_SECRET_KEYS=[KEY_A])
class EncryptedTextFieldTests(SimpleTestCase):
    def test_write_encrypts_and_read_decrypts(self):
        field = crypto.EncryptedTextField()
        token = field.get_prep_value(SECRET)
        self.assertTrue(token.startswith(crypto.PREFIX))
        self.assertNotIn(SECRET, token)
        self.assertEqual(field.from_db_value(token, None, None), SECRET)

    def test_legacy_plain_value_is_refused_on_read(self):
        with self.assertRaises(crypto.SecretDecryptionError):
            crypto.EncryptedTextField().from_db_value(SECRET, None, None)

    def test_none_passes_through(self):
        field = crypto.EncryptedTextField()
        self.assertIsNone(field.get_prep_value(None))
        self.assertIsNone(field.from_db_value(None, None, None))


class SystemCheckRegistrationTests(SimpleTestCase):
    def test_check_is_registered(self):
        self.assertIn(crypto.check_payment_secret_keys, registry.get_checks())
