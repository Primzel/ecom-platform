"""Server-side signing of store-tier theme packages (SC-12, SC-13).

The platform signs every store upload itself, with one dedicated Ed25519 key that THEME_TRUSTED_KEYS lists with tier
"store". That tier is trusted for store themes only (signing.verify matches key tier to theme tier), and the platform
and partner flows refuse store manifests, so this key can never put a store theme in front of another store.
The private PEM comes from a file the secrets store mounts; it is read on each call, never cached, and neither it nor
its path's contents appear in logs or errors.
"""
from django.conf import settings
from django.core.exceptions import ImproperlyConfigured

from apps.themes.package import digest
from apps.themes.signing import public_key_of, sign, trusted_keys

STORE_TIER = 'store'


def sign_store_package(package):
    """Return the signature file bytes for a store package. Raises ImproperlyConfigured, signing nothing, unless the
    configured key id is a trusted key of tier "store" and its key file can be read."""
    key_id = settings.THEME_STORE_SIGNING_KEY_ID
    key_file = settings.THEME_STORE_SIGNING_KEY_FILE
    trusted = trusted_keys().get(key_id) if key_id else None
    if not trusted or trusted.get('tier') != STORE_TIER:
        raise ImproperlyConfigured('THEME_STORE_SIGNING_KEY_ID must name a trusted key of tier "store".')
    if not key_file:
        raise ImproperlyConfigured('THEME_STORE_SIGNING_KEY_FILE is not set.')
    try:
        with open(key_file, 'rb') as handle:
            private_pem = handle.read()
    except OSError:
        raise ImproperlyConfigured('The store signing key file cannot be read.') from None
    package_digest = digest(package)
    try:
        matches = public_key_of(private_pem) == trusted.get('public_key')
        signature = sign(private_pem, key_id, package_digest) if matches else None
    except Exception:  # unparsable or non-Ed25519 key: say so without echoing anything from the file
        raise ImproperlyConfigured('The store signing key file does not hold a usable Ed25519 private key.') from None
    if signature is None:
        raise ImproperlyConfigured('The store signing key file does not match the trusted public key.')
    return signature
