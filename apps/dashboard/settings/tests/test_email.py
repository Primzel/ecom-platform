from django.core import mail
from django.test import override_settings

from apps.communication.utils import Dispatcher as CommunicationDispatcher
from apps.customer.utils import Dispatcher as CustomerDispatcher
from apps.dashboard.settings.tests.utils import TenantTestCase, make_setting

MESSAGES = {'subject': 'ACME-TEST subject', 'body': 'ACME-TEST body', 'html': ''}
RECIPIENT = 'customer@example.test'


class DispatcherTests(TenantTestCase):
    def setUp(self):
        super().setUp()
        override = override_settings(OSCAR_FROM_EMAIL='platform@example.test')
        override.enable()
        self.addCleanup(override.disable)

    def send_customer(self):
        CustomerDispatcher().send_email_messages(RECIPIENT, MESSAGES)
        return mail.outbox[-1].from_email

    def send_communication(self):
        CommunicationDispatcher().send_email_messages(RECIPIENT, MESSAGES, 'platform@example.test')
        return mail.outbox[-1].from_email

    def test_saved_sender_is_used(self):
        make_setting(store_from_email='shop@example.test')
        self.assertEqual(self.send_customer(), 'shop@example.test')
        self.assertEqual(self.send_communication(), 'shop@example.test')

    def test_default_sender_without_an_address(self):
        make_setting()
        self.assertEqual(self.send_customer(), 'platform@example.test')
        self.assertEqual(self.send_communication(), 'platform@example.test')

    def test_default_sender_without_settings(self):
        # The communication dispatcher used to crash here (AttributeError on None).
        self.assertEqual(self.send_customer(), 'platform@example.test')
        self.assertEqual(self.send_communication(), 'platform@example.test')
