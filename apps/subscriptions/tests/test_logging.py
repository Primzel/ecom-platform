import logging

from django.conf import settings
from django.test import SimpleTestCase


class SecurityLoggingTests(SimpleTestCase):
    """Security and audit lines must reach central logging (logstash), not stderr's last resort."""

    def test_security_loggers_have_central_handlers(self):
        for name in ('primzel.audit', 'primzel.subscriptions'):
            with self.subTest(logger=name):
                config = settings.LOGGING['loggers'].get(name)
                self.assertIsNotNone(config)
                self.assertIn('logstash', config['handlers'])
                self.assertEqual(config['level'], 'INFO')
                self.assertFalse(config['propagate'])
                logger = logging.getLogger(name)
                self.assertTrue(logger.handlers)
                self.assertTrue(logger.isEnabledFor(logging.INFO))
