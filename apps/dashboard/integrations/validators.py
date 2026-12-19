"""Every rule for staff input. Services call these before saving and again before rendering."""
import re
from urllib.parse import urlsplit

from django.core.exceptions import ValidationError
from django.utils.translation import gettext as _

from apps.dashboard.integrations.constants import MAX_CODE_BYTES, MAX_HOSTS, MAX_URL_LENGTH

_LABEL = r'(?!-)[a-z0-9-]{1,63}(?<!-)'
_HOST = re.compile(_LABEL + r'(?:\.' + _LABEL + r')+')
_NUMERIC_HOST = re.compile(r'[0-9.]+')
_CONTROL = re.compile(r'[\x00-\x1f\x7f]')
FORBIDDEN_IN_CODE = ('<script', '</script', '<!--')


def validate_provider_config(provider, config):
    names = [field.name for field in provider.fields]
    if not isinstance(config, dict) or sorted(config) != sorted(names):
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
    host = value.strip().lower()
    wildcard = host.startswith('*.')
    bare = host[2:] if wildcard else host
    try:
        bare = bare.encode('idna').decode('ascii')
    except UnicodeError:
        raise ValidationError(_('"%(host)s" is not a valid host name.') % {'host': value})
    if not _HOST.fullmatch(bare) or _NUMERIC_HOST.fullmatch(bare) or (wildcard and bare.count('.') < 1):
        raise ValidationError(_('"%(host)s" is not a valid host name. Use a name such as cdn.example.com '
                                'or *.example.com, without https:// or a path.') % {'host': value})
    return ('*.' if wildcard else '') + bare


def validate_hosts(values, required):
    if not isinstance(values, list):
        raise ValidationError(_('Enter one host per line.'))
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
            or _CONTROL.search(url) or '\\' in url or ' ' in url:
        raise ValidationError(message)
    parts = urlsplit(url)
    try:
        port = parts.port
    except ValueError:
        raise ValidationError(message)
    if parts.scheme != 'https' or '@' in parts.netloc or port not in (None, 443) or not parts.hostname:
        raise ValidationError(message)
    try:
        host = normalise_host(parts.hostname)
    except ValidationError:
        raise ValidationError(message)
    if not host_allowed(host, hosts):
        raise ValidationError(message)
    return url


def validate_code(code):
    if not isinstance(code, str) or not code.strip():
        raise ValidationError(_('Enter the JavaScript to run.'))
    if len(code.encode('utf-8')) > MAX_CODE_BYTES:
        raise ValidationError(_('Scripts can be at most 20 KB.'))
    if '\x00' in code:
        raise ValidationError(_('The script contains characters that are not allowed.'))
    lowered = code.lower()
    if any(token in lowered for token in FORBIDDEN_IN_CODE):
        raise ValidationError(_('Paste JavaScript only, without <script> tags or HTML comments.'))
    return code


def validate_name(value):
    if not isinstance(value, str) or not value.strip() or len(value.strip()) > 100 or _CONTROL.search(value):
        raise ValidationError(_('Enter a name of up to 100 characters.'))
    return value.strip()


def validate_banner_text(value):
    if not isinstance(value, str) or not value.strip() or len(value.strip()) > 500:
        raise ValidationError(_('Enter up to 500 characters.'))
    return value.strip()


def validate_privacy_url(value):
    message = _('Enter an https:// address or a path on this store, such as /privacy/.')
    if not isinstance(value, str):
        raise ValidationError(message)
    if value == '':
        return value
    if value != value.strip() or _CONTROL.search(value) or '\\' in value or ' ' in value \
            or len(value) > MAX_URL_LENGTH:
        raise ValidationError(message)
    if value.startswith('/'):
        if value.startswith('//'):
            raise ValidationError(message)
        return value
    parts = urlsplit(value)
    if parts.scheme != 'https' or not parts.hostname or '@' in parts.netloc:
        raise ValidationError(message)
    return value
