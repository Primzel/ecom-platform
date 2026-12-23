"""Ed25519 signatures over a package's SHA-256 digest. Uses the `cryptography` package only.

A signature file is JSON: {"key_id": "...", "alg": "ed25519", "sig": "<base64>"}. A signature is accepted only when its
key is listed in settings.THEME_TRUSTED_KEYS and that key's tier matches the theme's tier. There is no way to skip
verification.
"""
import base64
import binascii
import json

from cryptography.exceptions import InvalidSignature
from cryptography.hazmat.primitives import serialization
from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PrivateKey, Ed25519PublicKey
from django.conf import settings

from apps.themes.errors import SignatureInvalid

ALGORITHM = 'ed25519'


def generate_keypair():
    """Return (private key PEM bytes, public key as base64 text) for a new Ed25519 key."""
    private_key = Ed25519PrivateKey.generate()
    private_pem = private_key.private_bytes(serialization.Encoding.PEM, serialization.PrivateFormat.PKCS8,
                                            serialization.NoEncryption())
    public_raw = private_key.public_key().public_bytes(serialization.Encoding.Raw, serialization.PublicFormat.Raw)
    return private_pem, base64.b64encode(public_raw).decode('ascii')


def public_key_of(private_pem):
    private_key = serialization.load_pem_private_key(private_pem, password=None)
    raw = private_key.public_key().public_bytes(serialization.Encoding.Raw, serialization.PublicFormat.Raw)
    return base64.b64encode(raw).decode('ascii')


def sign(private_pem, key_id, digest):
    """Sign a package digest (raw SHA-256 bytes). Returns the signature file's bytes."""
    private_key = serialization.load_pem_private_key(private_pem, password=None)
    if not isinstance(private_key, Ed25519PrivateKey):
        raise SignatureInvalid('Theme signing keys must be Ed25519.')
    signature = private_key.sign(digest)
    return json.dumps({'key_id': key_id, 'alg': ALGORITHM, 'sig': base64.b64encode(signature).decode('ascii')},
                      sort_keys=True).encode('utf-8')


def verify(signature_file, digest, *, expected_tier):
    """Check a signature file against a digest. Returns the key id; raises SignatureInvalid otherwise."""
    try:
        data = json.loads(signature_file)
        key_id = data['key_id']
        algorithm = data['alg']
        signature = base64.b64decode(data['sig'], validate=True)
    except (TypeError, ValueError, KeyError, binascii.Error, UnicodeDecodeError):
        raise SignatureInvalid('The signature file is malformed.')
    if algorithm != ALGORITHM:
        raise SignatureInvalid('Unsupported signature algorithm.')
    trusted = settings.THEME_TRUSTED_KEYS.get(key_id) if isinstance(key_id, str) else None
    if not trusted:
        raise SignatureInvalid(f'Signing key {key_id!r} is not trusted.')
    if trusted.get('tier') != expected_tier:
        raise SignatureInvalid(f'Signing key {key_id!r} may not sign {expected_tier} themes.')
    try:
        public_key = Ed25519PublicKey.from_public_bytes(base64.b64decode(trusted['public_key'], validate=True))
        public_key.verify(signature, digest)
    except (InvalidSignature, ValueError, KeyError, binascii.Error):
        raise SignatureInvalid('The package signature does not match.')
    return key_id
