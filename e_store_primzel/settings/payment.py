import os
import sys

from django.utils.translation import gettext_lazy as _

OSCAR_PAYMENT_METHODS = (
    ('cod', _('Cash on delivery')),
    ('custom_payment', _('Credit / Debit card')),
)


# Fernet keys for payment gateway secrets, comma-separated. The first key encrypts; all keys decrypt.
# Never commit a key. Keys are case-sensitive, so they are not lower-cased.
PAYMENT_SECRET_KEYS = [key.strip() for key in os.getenv('PAYMENT_SECRET_KEYS', '').split(',') if key.strip()]

if not PAYMENT_SECRET_KEYS and len(sys.argv) > 1 and sys.argv[1] == 'test':
    # Test runs only: a throwaway key that lives for this process. Not a fallback for any other command.
    # The key is per process and is not shared across parallel test workers.
    from cryptography.fernet import Fernet
    PAYMENT_SECRET_KEYS = [Fernet.generate_key().decode('ascii')]
