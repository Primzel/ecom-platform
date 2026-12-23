"""Rules for the storefront footer's content: which icons and social networks exist, and how the stored JSON is
checked. Every value goes into the eggs footer template, which autoescapes it; these rules keep it to plain,
bounded text and https links."""
import re
import unicodedata
from urllib.parse import urlparse

from django.core.exceptions import ValidationError
from django.utils.translation import gettext as _

MAX_FEATURES = 4
TITLE_MAX = 60
TEXT_MAX = 120
URL_MAX = 500
COPYRIGHT_MAX = 200

# Cartzilla icons the eggs theme ships (class czi-<name>). Staff pick from these; never a free class string.
FEATURE_ICONS = ['rocket', 'delivery', 'truck', 'currency-exchange', 'support', 'card', 'security-check', 'gift',
                 'store', 'discount']

# (key, label, icon), in storefront order. No TikTok: the theme has no icon for it.
SOCIAL_NETWORKS = [
    ('facebook', 'Facebook', 'facebook'),
    ('instagram', 'Instagram', 'instagram'),
    ('x', 'X', 'twitter'),
    ('youtube', 'YouTube', 'youtube'),
    ('pinterest', 'Pinterest', 'pinterest'),
    ('linkedin', 'LinkedIn', 'linkedin'),
]
SOCIAL_KEYS = [key for key, _label, _icon in SOCIAL_NETWORKS]

FEATURE_KEYS = {'icon', 'title', 'text'}
CONTROL_CHARS = re.compile(r'[\x00-\x1f\x7f]')
# Invisible or direction-changing characters: controls, formats (bidi marks, zero-width), line and paragraph separators.
HIDDEN_CATEGORIES = {'Cc', 'Cf', 'Zl', 'Zp'}


def _has_hidden_chars(value):
    return bool(CONTROL_CHARS.search(value)) or any(unicodedata.category(char) in HIDDEN_CATEGORIES for char in value)


def _line(value, limit):
    """One stripped line of text of at most `limit` characters."""
    if not isinstance(value, str):
        raise ValidationError(_('Enter text.'))
    value = value.strip()
    if _has_hidden_chars(value):
        raise ValidationError(_('Use a single line of text.'))
    if len(value) > limit:
        raise ValidationError(_('Use at most %(limit)d characters.') % {'limit': limit})
    return value


def clean_features(value):
    """A list of at most MAX_FEATURES boxes, each exactly {icon, title, text}. Returns the cleaned list."""
    if not isinstance(value, list):
        raise ValidationError(_('Send a list of boxes.'))
    if len(value) > MAX_FEATURES:
        raise ValidationError(_('Add at most %(max)d boxes.') % {'max': MAX_FEATURES})
    cleaned = []
    for number, box in enumerate(value, start=1):
        if not isinstance(box, dict) or set(box) != FEATURE_KEYS:
            raise ValidationError(_('Box %(number)d: send an icon, a title and a text.') % {'number': number})
        if box['icon'] not in FEATURE_ICONS:
            raise ValidationError(_('Box %(number)d: choose an icon from the list.') % {'number': number})
        try:
            title, text = _line(box['title'], TITLE_MAX), _line(box['text'], TEXT_MAX)
        except ValidationError as error:
            raise ValidationError(_('Box %(number)d: %(error)s') % {'number': number, 'error': error.messages[0]})
        if not title:
            raise ValidationError(_('Box %(number)d: enter a title.') % {'number': number})
        cleaned.append({'icon': box['icon'], 'title': title, 'text': text})
    return cleaned


def _https_url(value):
    if (not isinstance(value, str) or not value or len(value) > URL_MAX or value != value.strip()
            or ' ' in value or '\\' in value or _has_hidden_chars(value)):
        return None
    try:
        parsed = urlparse(value)
        host = parsed.hostname
    except ValueError:
        return None
    if parsed.scheme != 'https' or not host or parsed.username is not None or parsed.password is not None:
        return None
    return value


def clean_social_links(value):
    """{network key: https URL} for known networks. Empty values are dropped; unknown keys are refused."""
    if not isinstance(value, dict):
        raise ValidationError(_('Send the links as an object.'))
    if set(value) - set(SOCIAL_KEYS):
        raise ValidationError(_('Unknown social network.'))
    cleaned = {}
    for key, label, _icon in SOCIAL_NETWORKS:
        url = value.get(key)
        if url in (None, ''):
            continue
        if _https_url(url) is None:
            raise ValidationError(_('%(network)s: enter a link starting with https://.') % {'network': label})
        cleaned[key] = url
    return cleaned


def clean_copyright(value):
    return _line(value, COPYRIGHT_MAX)
