"""Every rule for staff input. Services call these before saving and again before rendering."""
import re
from urllib.parse import urlsplit

from django.core.exceptions import ValidationError
from django.utils.translation import gettext as _

from apps.dashboard.integrations.constants import MAX_CODE_BYTES, MAX_HOSTS, MAX_URL_LENGTH

_LABEL = r'(?!-)[a-z0-9-]{1,63}(?<!-)'
_HOST = re.compile(_LABEL + r'(?:\.' + _LABEL + r')+')
# WHATWG "ends in a number": browsers parse such hosts as IPv4 (0x7f.1, 127.0.0.0x1, ...).
_NUMBER_LABEL = re.compile(r'[0-9]+|0x[0-9a-f]*')
_CONTROL = re.compile(r'[\x00-\x1f\x7f]')
_BANNER_CONTROL = re.compile(r'[\x00-\x08\x0b\x0c\x0e-\x1f\x7f]')
_BIDI_ZERO_WIDTH = re.compile('[\u061c\u200b-\u200f\u2028\u2029\u202a-\u202e\u2066-\u2069\ufeff]')
_SURROGATE = re.compile('[\ud800-\udfff]')
# RFC 3986 characters minus the apostrophe: nothing that can leave an attribute or HTML context.
_URL_CHARS = re.compile(r"[A-Za-z0-9\-._~:/?#\[\]@!$&()*+,;=%]+")
FORBIDDEN_IN_CODE = ('<script', '</script', '<!--')


def validate_provider_config(provider, config):
    names = [field.name for field in provider.fields]
    if not isinstance(config, dict) or not all(isinstance(key, str) for key in config) \
            or set(config) != set(names):
        raise ValidationError({names[0]: [_('Enter the %(label)s.') % {'label': provider.fields[0].label}]})
    errors, cleaned = {}, {}
    for field in provider.fields:
        value = config[field.name]
        if isinstance(value, str) and field.pattern.fullmatch(value):
            cleaned[field.name] = value
        else:
            errors[field.name] = [_('This is not a valid %(label)s. %(help)s')
                                  % {'label': field.label, 'help': field.help_text}]
    if errors:
        raise ValidationError(errors)
    return cleaned


def normalise_host(value):
    if not isinstance(value, str):
        raise ValidationError(_('Enter a host name.'))
    # Check the raw value: str.strip() also removes non-ASCII whitespace such as \xa0, which would hide it.
    if not value.isascii():
        raise ValidationError(_('"%(host)s" is not a valid host name. Enter internationalised names in their '
                                'xn-- (punycode) form.') % {'host': value})
    host = value.strip().lower()
    wildcard = host.startswith('*.')
    bare = host[2:] if wildcard else host
    if not _HOST.fullmatch(bare) or _NUMBER_LABEL.fullmatch(bare.rsplit('.', 1)[-1]):
        raise ValidationError(_('"%(host)s" is not a valid host name. Use a name such as cdn.example.com '
                                'or *.example.com, without https:// or a path.') % {'host': value})
    return ('*.' if wildcard else '') + bare


def validate_hosts(values, required):
    if not isinstance(values, list):
        raise ValidationError(_('Enter one host per line.'))
    if len(values) > MAX_HOSTS * 5:
        raise ValidationError(_('List at most %(max)s hosts.') % {'max': MAX_HOSTS})
    hosts = []
    for value in values:
        host = normalise_host(value)
        if host not in hosts:
            hosts.append(host)
    if required and not hosts:
        raise ValidationError(_('List the host the script loads from.'))
    if len(hosts) > MAX_HOSTS:
        raise ValidationError(_('List at most %(max)s hosts.') % {'max': MAX_HOSTS})
    return hosts


def host_allowed(host, patterns):
    for pattern in patterns:
        if pattern.startswith('*.'):
            if host.endswith(pattern[1:]) and host != pattern[2:]:
                return True
        elif host == pattern:
            return True
    return False


def validate_src_url(url, hosts):
    message = _('Enter an https:// address on one of the allowed hosts.')
    if not isinstance(url, str) or not url or len(url) > MAX_URL_LENGTH or url != url.strip() \
            or not url.isascii() or not _URL_CHARS.fullmatch(url):
        raise ValidationError(message)
    try:
        parts = urlsplit(url)
        port = parts.port
    except ValueError:
        raise ValidationError(message)
    if parts.scheme != 'https' or '@' in parts.netloc or '*' in (parts.hostname or '') or port not in (None, 443) or not parts.hostname:
        raise ValidationError(message)
    try:
        host = normalise_host(parts.hostname)
    except ValidationError:
        raise ValidationError(message)
    if host != parts.hostname or not host_allowed(host, hosts):
        raise ValidationError(message)
    return url


def validate_code(code):
    if not isinstance(code, str) or not code.strip():
        raise ValidationError(_('Enter the JavaScript to run.'))
    try:
        encoded = code.encode('utf-8')
    except UnicodeEncodeError:
        raise ValidationError(_('The script contains characters that are not allowed.'))
    if len(encoded) > MAX_CODE_BYTES:
        raise ValidationError(_('Scripts can be at most 20 KB.'))
    if '\x00' in code:
        raise ValidationError(_('The script contains characters that are not allowed.'))
    lowered = code.lower()
    if any(token in lowered for token in FORBIDDEN_IN_CODE):
        raise ValidationError(_('Paste JavaScript only, without <script> tags or HTML comments.'))
    return code


def validate_name(value):
    if not isinstance(value, str) or not value.strip() or len(value.strip()) > 100 \
            or _CONTROL.search(value) or _SURROGATE.search(value) or _BIDI_ZERO_WIDTH.search(value):
        raise ValidationError(_('Enter a name of up to 100 characters.'))
    return value.strip()


def validate_banner_text(value):
    if not isinstance(value, str) or not value.strip() or len(value.strip()) > 500 \
            or _BANNER_CONTROL.search(value) or _SURROGATE.search(value):
        raise ValidationError(_('Enter up to 500 characters.'))
    return value.strip()


def validate_privacy_url(value):
    message = _('Enter an https:// address or a path on this store, such as /privacy/.')
    if not isinstance(value, str):
        raise ValidationError(message)
    if value == '':
        return value
    if value != value.strip() or not value.isascii() or not _URL_CHARS.fullmatch(value) \
            or len(value) > MAX_URL_LENGTH:
        raise ValidationError(message)
    if value.startswith('/'):
        if value.startswith('//'):
            raise ValidationError(message)
        return value
    try:
        parts = urlsplit(value)
    except ValueError:
        raise ValidationError(message)
    if parts.scheme != 'https' or not parts.hostname or '@' in parts.netloc:
        raise ValidationError(message)
    return value
