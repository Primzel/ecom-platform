"""TenantMailBackend: the one EMAIL_BACKEND, which picks the mail server each time it opens a connection.

The store's own server (strict checks), the platform default, the server environment, otherwise MailNotConfigured
(see apps.mail.resolver). For store and platform servers the port, TLS mode and host syntax are checked, the host is
resolved (store servers: every address must be public), and the socket connects to the first checked address, so a
DNS change between check and connect can't redirect it. TLS still verifies the certificate against the configured
host name (SNI and hostname checking use it), with the default trust store.

Every outcome is audited once on primzel.audit, with the resolved scope and a result code only (see apps.mail.audit):
refused (checks failed, before any socket), connect_failed (connect, TLS or login raised), sent or send_failed (one
line per message). fail_silently keeps Django's behaviour: OSError while connecting and SMTPException while sending are
swallowed after the line is written, anything else is raised.
"""
import contextlib
import copy
import functools
import smtplib
import ssl

from django.conf import settings
from django.core.mail.backends.smtp import EmailBackend
from django.utils.functional import cached_property

from apps.mail.audit import audit
from apps.mail.crypto import MailKeysNotConfigured, MailSecretDecryptionError
from apps.mail.guards import CONNECT_TIMEOUT, MailHostRefused, check_static, resolve_addresses
from apps.mail.resolver import MailNotConfigured, resolve_config


class _Pinned:
    """Connects the socket to a checked address. smtplib keeps the configured host name in self._host, which
    starttls() and SMTP_SSL use for SNI and the certificate check."""

    def __init__(self, host='', port=0, *, address, **kwargs):
        self._pinned_address = address
        super().__init__(host, port, **kwargs)

    def _get_socket(self, host, port, timeout):
        return super()._get_socket(self._pinned_address, port, timeout)


class PinnedSMTP(_Pinned, smtplib.SMTP):
    pass


class PinnedSMTP_SSL(_Pinned, smtplib.SMTP_SSL):
    pass


def _refusal_reason(error):
    if isinstance(error, MailHostRefused):
        return error.reason
    if isinstance(error, MailNotConfigured):
        return 'not_configured'
    return type(error).__name__


class TenantMailBackend(EmailBackend):
    _config = None
    _address = None

    @property
    def _scope(self):
        return self._config.scope if self._config else '-'

    @contextlib.contextmanager
    def _raising(self):
        """Let Django's code raise even when fail_silently is set, so the failure can be audited by class name; the
        callers then apply fail_silently exactly as Django would."""
        silent, self.fail_silently = self.fail_silently, False
        try:
            yield silent
        finally:
            self.fail_silently = silent

    def open(self):
        if self.connection:
            return False
        config = None
        try:
            config = resolve_config()
            self._apply(config)
        except (MailNotConfigured, MailHostRefused, MailKeysNotConfigured, MailSecretDecryptionError) as error:
            audit('refused', config.scope if config else '-', None, result=_refusal_reason(error))
            if self.fail_silently:
                return None
            raise
        with self._raising() as silent:
            try:
                return super().open()
            except Exception as error:
                audit('connect_failed', self._scope, None, result=type(error).__name__)
                if silent and isinstance(error, OSError):  # Django's open() swallows OSError only
                    return None
                raise

    def _apply(self, config):
        self._config, self._address = config, None
        self.host, self.port = config.host, config.port
        self.username, self.password = config.username, config.password
        self.use_ssl, self.use_tls = config.security == 'ssl', config.security == 'starttls'
        if config.scope == 'environment':
            return  # the operator's own settings: Django's normal behaviour
        check_static(config.host, config.port, config.security)
        self._address = resolve_addresses(config.host, config.port, public_only=config.public_only)[0]
        self.timeout = CONNECT_TIMEOUT

    @cached_property
    def _verified_context(self):
        return ssl.create_default_context()  # CERT_REQUIRED, check_hostname=True, system trust store

    @property
    def ssl_context(self):
        if self._address is None:
            return super().ssl_context
        return self._verified_context

    @property
    def connection_class(self):
        if self._address is None:
            return super().connection_class
        return functools.partial(PinnedSMTP_SSL if self.use_ssl else PinnedSMTP, address=self._address)

    def _send(self, email_message):
        from_email = self._config.from_email if self._config else ''
        defaults = {settings.DEFAULT_FROM_EMAIL, getattr(settings, 'OSCAR_FROM_EMAIL', None)} - {None, ''}
        if from_email and email_message.from_email in defaults:
            email_message = copy.copy(email_message)
            email_message.from_email = from_email
        if not email_message.recipients():
            return super()._send(email_message)  # nothing is attempted: Django returns False, nothing to audit
        with self._raising() as silent:
            try:
                sent = super()._send(email_message)
            except Exception as error:
                audit('send_failed', self._scope, None, result=type(error).__name__)
                if silent and isinstance(error, smtplib.SMTPException):  # Django's _send() swallows these only
                    return False
                raise
        audit('sent', self._scope, None)
        return sent
