import json

from django.test import SimpleTestCase, override_settings

from apps.themes.errors import SignatureInvalid
from apps.themes.package import digest
from apps.themes.signing import sign, verify
from apps.themes.tests.helpers import TestKeys

KEYS = TestKeys()


@override_settings(THEME_TRUSTED_KEYS=KEYS.trusted)
class SigningTests(SimpleTestCase):
    def setUp(self):
        self.digest = digest(b'ACME-TEST package')
        self.signature = sign(KEYS.platform_private, 'acme-test-key-platform', self.digest)

    def test_round_trip(self):
        self.assertEqual(verify(self.signature, self.digest, expected_tier='platform'), 'acme-test-key-platform')

    def test_tampered_package(self):
        with self.assertRaises(SignatureInvalid):
            verify(self.signature, digest(b'ACME-TEST packagf'), expected_tier='platform')

    def test_untrusted_key(self):
        signature = sign(KEYS.platform_private, 'acme-test-key-unknown', self.digest)
        with self.assertRaises(SignatureInvalid):
            verify(signature, self.digest, expected_tier='platform')

    def test_key_id_swapped_to_another_trusted_key(self):
        data = json.loads(self.signature)
        data['key_id'] = 'acme-test-key-partner'
        with self.assertRaises(SignatureInvalid):
            verify(json.dumps(data).encode(), self.digest, expected_tier='partner')

    def test_partner_key_cannot_sign_platform_theme(self):
        signature = sign(KEYS.partner_private, 'acme-test-key-partner', self.digest)
        self.assertEqual(verify(signature, self.digest, expected_tier='partner'), 'acme-test-key-partner')
        with self.assertRaises(SignatureInvalid):
            verify(signature, self.digest, expected_tier='platform')

    def test_malformed(self):
        for signature in (b'', b'{', b'{"key_id": "x"}', b'{"key_id": "acme-test-key-platform", "alg": "rsa", "sig": ""}',
                          b'{"key_id": "acme-test-key-platform", "alg": "ed25519", "sig": "!!"}'):
            with self.subTest(signature), self.assertRaises(SignatureInvalid):
                verify(signature, self.digest, expected_tier='platform')

    @override_settings(THEME_TRUSTED_KEYS={})
    def test_nothing_trusted_means_nothing_verifies(self):
        with self.assertRaises(SignatureInvalid):
            verify(self.signature, self.digest, expected_tier='platform')
