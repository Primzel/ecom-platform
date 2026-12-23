"""Reads and writes for the announcement bar. Views stay thin; every rule lives here.

The editor sends the whole bar in one payload: the four settings and the full, ordered message list. Every write
sends the version the page last saw: a mismatch is a 409, so one staff user never silently overwrites another's
changes.

The storefront reads a per-store cached copy labelled with the bar's version. The cache is per process
(LocMemCache, one per gunicorn worker), so a delete in the worker that saved would leave the others stale: each
page instead reads the version (one primary-key query) and rebuilds the copy when it has changed.
"""
import json
import logging

from django.core.cache import cache
from django.core.exceptions import PermissionDenied
from django.db import IntegrityError, connection, transaction
from django.utils.translation import gettext as _, gettext_lazy

from apps.dashboard.ajax import ConflictError, InvalidData, form_errors
from apps.dashboard.announcements.forms import (BAR_FIELDS, MESSAGE_FIELDS, AnnouncementBarForm,
                                                AnnouncementMessageForm)
from apps.dashboard.announcements.models import (BAR_PK, DEFAULT_INTERVAL, INTERVAL_MAX, INTERVAL_MIN,
                                                 MAX_MESSAGES, MAX_TEXT_LENGTH, AnnouncementBar,
                                                 AnnouncementMessage)

audit_logger = logging.getLogger('primzel.audit')

# The storefront copy also holds resolved link URLs, so it expires even without a write: a product or category
# made private elsewhere stops being linked within this time.
CACHE_SECONDS = 300
STYLE_CLASSES = {
    AnnouncementBar.STYLE_DARK: 'topbar-dark bg-dark',
    AnnouncementBar.STYLE_LIGHT: 'topbar-light bg-secondary',
    AnnouncementBar.STYLE_BRAND: 'topbar-dark topbar-brand bg-accent',
}
TARGET_FIELDS = ('link_category', 'link_product', 'link_page')
TEXT_PAYLOAD_FIELDS = ('text', 'link_type', 'link_url', 'starts_at', 'ends_at')


class StaleBarError(ConflictError):
    message = gettext_lazy('The announcement bar was changed by someone else. Reload to see it; '
                           'your changes have not been saved.')


def audit(action, user, fields=()):
    # Field names only: never message text or URLs.
    audit_logger.info('announcement_bar_audit action=%s fields=%s user_id=%s schema=%s', action,
                      ','.join(sorted(fields)) or '-', getattr(user, 'pk', None), connection.schema_name)


def _require_staff(user):
    """Data-layer authorisation, in addition to the views': allow active staff only, deny everything else."""
    if user is None or not (user.is_authenticated and user.is_active and user.is_staff):
        raise PermissionDenied


def cache_key():
    return 'announcement-bar:v1:{}'.format(connection.schema_name)


def _messages(bar):
    return (AnnouncementMessage.objects.filter(bar=bar).order_by('position', 'pk')
            .select_related('link_category', 'link_product', 'link_page'))


def _iso(value):
    return value.isoformat() if value else None


# ---------- reads ----------

def serialize_message(message, at):
    target = message.get_link_target()
    url = message.get_link_url()
    return {
        'id': message.pk,
        'text': message.text,
        'link_type': message.link_type,
        'target_id': target.pk if target is not None and message.link_type != message.LINK_URL else None,
        'target_label': message.get_target_label(),
        'link_url': message.link_url,
        'broken': bool(message.link_type) and url is None,
        'is_visible': message.is_visible,
        'starts_at': _iso(message.starts_at),
        'ends_at': _iso(message.ends_at),
        'status': message.status(at),
    }


def serialize(bar, at):
    """What the editor shows. `version` is None until the store's bar is first saved."""
    limits = {'max_messages': MAX_MESSAGES, 'max_text_length': MAX_TEXT_LENGTH,
              'interval_min': INTERVAL_MIN, 'interval_max': INTERVAL_MAX}
    if bar is None:
        return {'now': _iso(at), 'version': None, 'show_messages': True, 'autoplay': True,
                'interval_seconds': DEFAULT_INTERVAL, 'style': AnnouncementBar.STYLE_DARK, 'needs_review': False,
                'messages': [], 'limits': limits}
    return {
        'now': _iso(at),  # the server's clock: the preview decides which messages are live by it
        'version': bar.version,
        'show_messages': bar.show_messages,
        'autoplay': bar.autoplay,
        'interval_seconds': bar.interval_seconds,
        'style': bar.style,
        'needs_review': bar.needs_review,
        'messages': [serialize_message(message, at) for message in _messages(bar)],
        'limits': limits,
    }


def _storefront_copy(bar):
    """The cached, schedule-independent part of what the storefront shows: settings and visible messages."""
    return {
        'show_messages': bar.show_messages,
        'autoplay': bar.autoplay,
        'interval_seconds': bar.interval_seconds,
        'style': bar.style,
        'messages': [{
            'text': message.text,
            'url': message.get_link_url() if message.link_type else None,
            'starts_at': message.starts_at,
            'ends_at': message.ends_at,
        } for message in _messages(bar).filter(is_visible=True)],
    }


def storefront_bar(at):
    """What customers see at `at`: the bar's CSS class, the live messages in order, and the carousel options."""
    version = AnnouncementBar.objects.filter(pk=BAR_PK).values_list('updated_at', flat=True).first()
    copy = {}
    if version is not None:
        key = cache_key()
        cached = cache.get(key)
        if isinstance(cached, tuple) and len(cached) == 2 and cached[0] == version:
            copy = cached[1]
        else:
            bar = AnnouncementBar.current()
            if bar is not None:
                copy = _storefront_copy(bar)
                cache.set(key, (bar.updated_at, copy), CACHE_SECONDS)
    style = copy.get('style', AnnouncementBar.STYLE_DARK)
    messages = []
    if copy.get('show_messages'):
        messages = [{'text': m['text'], 'url': m['url'], 'external': bool(m['url']) and not m['url'].startswith('/')}
                    for m in copy.get('messages', [])
                    if (m['starts_at'] is None or at >= m['starts_at'])
                    and (m['ends_at'] is None or at < m['ends_at'])]
    rotating = len(messages) > 1
    options = {'mode': 'gallery', 'nav': False, 'controls': rotating,
               'autoplay': rotating and bool(copy.get('autoplay')),
               'autoplayTimeout': int(copy.get('interval_seconds') or DEFAULT_INTERVAL) * 1000}
    return {
        'style_class': STYLE_CLASSES.get(style, STYLE_CLASSES[AnnouncementBar.STYLE_DARK]),
        'messages': messages,
        'rotating': rotating,
        'carousel_options': json.dumps(options, sort_keys=True),
    }


# ---------- writes ----------

def _check_payload(data):
    """Type checks before the forms: booleans must be booleans, numbers numbers, text text."""
    errors = {}
    for name in ('show_messages', 'autoplay'):
        if name in data and not isinstance(data[name], bool):
            errors[name] = [_('Choose on or off.')]
    if 'interval_seconds' in data and (isinstance(data['interval_seconds'], bool)
                                       or not isinstance(data['interval_seconds'], int)):
        errors['interval_seconds'] = [_('Enter a whole number.')]
    if 'style' in data and not isinstance(data['style'], str):
        errors['style'] = [_('Choose a style.')]
    messages = data.get('messages', [])
    if not isinstance(messages, list) or not all(isinstance(m, dict) for m in messages):
        errors['messages'] = [_('Invalid message list.')]
    elif len(messages) > MAX_MESSAGES:
        errors['messages'] = [_('Use at most %(count)s messages.') % {'count': MAX_MESSAGES}]
    if errors:
        raise InvalidData(errors)
    for index, message in enumerate(messages):
        prefix = 'messages.{}.'.format(index)
        for name in TEXT_PAYLOAD_FIELDS:
            if message.get(name) is not None and not isinstance(message[name], str):
                errors[prefix + name] = [_('Enter text.')]
        if 'is_visible' in message and not isinstance(message['is_visible'], bool):
            errors[prefix + 'is_visible'] = [_('Choose on or off.')]
        for name in TARGET_FIELDS + ('id',):
            value = message.get(name)
            if value is not None and (isinstance(value, bool) or not isinstance(value, int)):
                errors[prefix + name] = [_('Invalid id.')]
    if errors:
        raise InvalidData(errors)
    return messages


def _message_snapshot(bar):
    return [(m.pk, *(getattr(m, f + '_id') if f in TARGET_FIELDS else getattr(m, f) for f in MESSAGE_FIELDS))
            for m in AnnouncementMessage.objects.filter(bar=bar).order_by('position', 'pk')]


def save_bar(data, user):
    """Create the store's bar (when data['version'] is None) or replace its settings and messages with `data`.
    Messages with an `id` update that message; without one they are new; missing ones are deleted. Returns the
    saved AnnouncementBar."""
    _require_staff(user)
    payloads = _check_payload(data)
    version = data.get('version')
    with transaction.atomic():
        if version is None:
            if AnnouncementBar.objects.filter(pk=BAR_PK).exists():
                raise StaleBarError()
            bar, action = AnnouncementBar(pk=BAR_PK), 'created'
        else:
            bar = AnnouncementBar.objects.select_for_update().filter(pk=BAR_PK).first()
            if bar is None or version != bar.version:
                raise StaleBarError()
            action = 'updated'

        current = {name: getattr(bar, name) for name in BAR_FIELDS}
        bar_form = AnnouncementBarForm({**current, **{k: data[k] for k in BAR_FIELDS if k in data}}, instance=bar)
        errors = {} if bar_form.is_valid() else form_errors(bar_form)

        existing = {}
        if action == 'updated':
            existing = {m.pk: m for m in AnnouncementMessage.objects.filter(bar=bar)}
        seen, message_forms = set(), []
        for index, payload in enumerate(payloads):
            prefix = 'messages.{}.'.format(index)
            message_id = payload.get('id')
            if message_id is not None and (message_id not in existing or message_id in seen):
                errors[prefix + 'id'] = [_('This message no longer exists. Reload the page.')]
                continue
            seen.add(message_id)
            values = {name: payload.get(name) for name in MESSAGE_FIELDS}
            values['is_visible'] = payload.get('is_visible', True)
            values['link_type'] = values['link_type'] or ''
            values['link_url'] = values['link_url'] or ''
            form = AnnouncementMessageForm(values, instance=existing.get(message_id) or AnnouncementMessage())
            if form.is_valid():
                message_forms.append(form)
            else:
                errors.update({prefix + field: messages for field, messages in form_errors(form).items()})
        if errors:
            raise InvalidData(errors)

        before = _message_snapshot(bar) if action == 'updated' else []
        changed = list(bar_form.changed_data) if action == 'updated' else list(BAR_FIELDS)
        try:
            with transaction.atomic():
                bar = bar_form.save(commit=False)
                bar.needs_review = False
                bar.save()
                kept = [form.instance.pk for form in message_forms if form.instance.pk]
                AnnouncementMessage.objects.filter(bar=bar).exclude(pk__in=kept).delete()
                for position, form in enumerate(message_forms):
                    message = form.save(commit=False)
                    message.bar, message.position = bar, position
                    message.save()
        except IntegrityError:
            # Another staff user created the bar at the same moment.
            raise StaleBarError()
        if _message_snapshot(bar) != before:
            changed.append('messages')
        # Other workers see the new version; this one also frees its old copy now.
        transaction.on_commit(lambda: cache.delete(cache_key()))
    audit(action, user, changed)
    return bar
