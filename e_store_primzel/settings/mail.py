import os
import sys

# Fernet keys for stored SMTP passwords, comma-separated. The first key encrypts; all keys decrypt.
# Separate from PAYMENT_SECRET_KEYS. Never commit a key. Keys are case-sensitive, so they are not lower-cased.
MAIL_SECRET_KEYS = [key.strip() for key in os.getenv('MAIL_SECRET_KEYS', '').split(',') if key.strip()]

if not MAIL_SECRET_KEYS and len(sys.argv) > 1 and sys.argv[1] == 'test':
    # Test runs only: a throwaway key that lives for this process. Not a fallback for any other command.
    from cryptography.fernet import Fernet
    MAIL_SECRET_KEYS = [Fernet.generate_key().decode('ascii')]
