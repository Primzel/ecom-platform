from django.test import override_settings

from apps.mail.checks import check_mail_secret_keys
from apps.mail.tests.helpers import TenantTestCase, override, platform_row, store_row

BACKEND = 'apps.mail.backends.TenantMailBackend'


class CheckTests(TenantTestCase):
    def ids(self):
        return [message.id for message in check_mail_secret_keys(None)]

    def test_warns_when_a_stored_password_has_no_key(self):
        store_row()
        override(self, EMAIL_BACKEND=BACKEND, MAIL_SECRET_KEYS=[])
        self.assertEqual(self.ids(), ['mail.W001'])

    def test_platform_password_counts(self):
        platform_row()
        override(self, EMAIL_BACKEND=BACKEND, MAIL_SECRET_KEYS=['not-a-fernet-key'])
        self.assertEqual(self.ids(), ['mail.W001'])

    def test_quiet_otherwise(self):
        store_row(password='')
        with override_settings(EMAIL_BACKEND=BACKEND, MAIL_SECRET_KEYS=[]):
            self.assertEqual(self.ids(), [])  # no stored password
        store_row()
        self.assertEqual(self.ids(), [])  # keys are set (the test key)
        with override_settings(EMAIL_BACKEND='django.core.mail.backends.console.EmailBackend', MAIL_SECRET_KEYS=[]):
            self.assertEqual(self.ids(), [])  # backend not in use
