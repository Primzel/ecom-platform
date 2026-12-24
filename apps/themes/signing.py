"""Ed25519 signatures over a package's SHA-256 digest. Uses the `cryptography` package only.

A signature file is JSON: {"key_id": "...", "alg": "ed25519", "sig": "<base64>"}. A signature is accepted only when its
key is listed in settings.THEME_TRUSTED_KEYS and that key's tier matches the theme's tier. There is no way to skip
verification.
"""
import base64
import binascii
import json
import os
from pathlib import Path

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


DEV_KEY_IDS = {'platform': 'dev-local-platform', 'partner': 'dev-local-partner'}


def dev_key_path():
    return Path(os.path.expanduser(settings.THEME_DEV_KEY_FILE))


def ensure_dev_key():
    """Create this machine's dev signing key on first use (0600, outside the repository). Returns the PEM bytes."""
    path = dev_key_path()
    if not path.is_file():
        path.parent.mkdir(parents=True, exist_ok=True, mode=0o700)
        private_pem, _ = generate_keypair()
        descriptor = os.open(path, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
        with os.fdopen(descriptor, 'wb') as handle:
            handle.write(private_pem)
    return path.read_bytes()


def trusted_keys():
    """settings.THEME_TRUSTED_KEYS, plus this machine's dev key when THEME_TRUST_DEV_KEY is on (dev only; it
    defaults to DEBUG). The dev key file is read on each call, so a new dev key needs no server restart."""
    keys = dict(settings.THEME_TRUSTED_KEYS)
    if settings.THEME_TRUST_DEV_KEY and dev_key_path().is_file():
        public = public_key_of(dev_key_path().read_bytes())
        for tier, key_id in DEV_KEY_IDS.items():
            keys[key_id] = {'public_key': public, 'tier': tier}
    return keys


def key_tier(key_id):
    return trusted_keys()[key_id]['tier']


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
    trusted = trusted_keys().get(key_id) if isinstance(key_id, str) else None
    if not trusted:
        raise SignatureInvalid(f'Signing key {key_id!r} is not trusted.')
    # expected_tier=None means "any trusted key": the caller must then check the theme's tier against key_tier().
    if expected_tier is not None and trusted.get('tier') != expected_tier:
        raise SignatureInvalid(f'Signing key {key_id!r} may not sign {expected_tier} themes.')
    try:
        public_key = Ed25519PublicKey.from_public_bytes(base64.b64decode(trusted['public_key'], validate=True))
        public_key.verify(signature, digest)
    except (InvalidSignature, ValueError, KeyError, binascii.Error):
        raise SignatureInvalid('The package signature does not match.')
    return key_id
