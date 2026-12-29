"""Form messages for refused mail servers. They name the problem and never echo the host or an address."""
from django.utils.translation import gettext as _

_MESSAGES = {
    'port': ('port', lambda: _('Use port 25, 465, 587 or 2525.')),
    'tls': ('security', lambda: _('Choose STARTTLS or SSL/TLS: unencrypted connections are not allowed.')),
    'syntax': ('host', lambda: _('Enter a host name such as smtp.example.com, without a port or scheme.')),
    'unresolvable': ('host', lambda: _("This host name can't be found. Check it and try again.")),
    'private': ('host', lambda: _('This host points to a private or reserved address. Use a public mail server.')),
}


def refusal_error(reason):
    """(field name, translated message) for a MailHostRefused reason code."""
    field, message = _MESSAGES[reason]
    return field, message()
