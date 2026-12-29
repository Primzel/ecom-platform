from cryptography.fernet import Fernet
from django.test import SimpleTestCase, override_settings

from apps.mail import crypto

KEY_A = Fernet.generate_key().decode('ascii')
KEY_B = Fernet.generate_key().decode('ascii')
SECRET = 'ACME-TEST-pass'


class CryptoTests(SimpleTestCase):
    def test_round_trip_uses_prefix(self):
        token = crypto.encrypt(SECRET)
        self.assertTrue(token.startswith('enc:v1:'))
        self.assertNotIn(SECRET, token)
        self.assertEqual(crypto.decrypt(token), SECRET)

    def test_empty_values_pass_through(self):
        self.assertEqual(crypto.encrypt(''), '')
        self.assertEqual(crypto.decrypt(''), '')

    @override_settings(MAIL_SECRET_KEYS=[])
    def test_missing_keys_raise(self):
        with self.assertRaises(crypto.MailKeysNotConfigured):
            crypto.encrypt(SECRET)

    @override_settings(MAIL_SECRET_KEYS=['not-a-fernet-key'])
    def test_invalid_key_raises(self):
        with self.assertRaises(crypto.MailKeysNotConfigured) as caught:
            crypto.encrypt(SECRET)
        self.assertNotIn('not-a-fernet-key', str(caught.exception))

    def test_wrong_key_error_has_no_value(self):
        with override_settings(MAIL_SECRET_KEYS=[KEY_A]):
            token = crypto.encrypt(SECRET)
        with override_settings(MAIL_SECRET_KEYS=[KEY_B]):
            with self.assertRaises(crypto.MailSecretDecryptionError) as caught:
                crypto.decrypt(token)
        self.assertNotIn(SECRET, str(caught.exception))
        self.assertNotIn(token, str(caught.exception))

    def test_plain_value_refused(self):
        with self.assertRaises(crypto.MailSecretDecryptionError):
            crypto.decrypt('plain')

    def test_first_key_encrypts_any_decrypts(self):
        with override_settings(MAIL_SECRET_KEYS=[KEY_A]):
            old = crypto.encrypt(SECRET)
        with override_settings(MAIL_SECRET_KEYS=[KEY_B, KEY_A]):
            self.assertEqual(crypto.decrypt(old), SECRET)
            new = crypto.encrypt(SECRET)
        with override_settings(MAIL_SECRET_KEYS=[KEY_B]):
            self.assertEqual(crypto.decrypt(new), SECRET)

    def test_independent_of_payment_keys(self):
        with override_settings(MAIL_SECRET_KEYS=[KEY_A], PAYMENT_SECRET_KEYS=[KEY_B]):
            token = crypto.encrypt(SECRET)
        with override_settings(MAIL_SECRET_KEYS=[KEY_B], PAYMENT_SECRET_KEYS=[KEY_A]):
            with self.assertRaises(crypto.MailSecretDecryptionError):
                crypto.decrypt(token)
