"""Reads and writes for the storefront footer settings. Same rules as the store settings: staff only, every
write sends the version the page last saw (409 on mismatch), and the audit line names fields, never values.

The storefront reads the footer through storefront_footer(): a plain dict cached per store and row version. The version
is in the cache key, so a save is seen at once by every worker (each has its own local cache) without any delete.
"""
import copy
import logging

from django.core.cache import cache
from django.core.exceptions import ValidationError
from django.db import IntegrityError, connection, transaction
from django.utils.translation import gettext as _, gettext_lazy

from apps.dashboard.ajax import ConflictError, InvalidData
from apps.dashboard.settings import footer
from apps.dashboard.settings.models import FooterSettings
from apps.dashboard.settings.services import _require_staff, audit

logger = logging.getLogger(__name__)

CACHE_TIMEOUT = 15 * 60
FIELDS = ['show_account_links', 'features', 'social_links', 'show_contact', 'show_payment_methods', 'copyright_text']
BOOLEAN_FIELDS = {'show_account_links', 'show_contact', 'show_payment_methods'}
CLEANERS = {'features': footer.clean_features, 'social_links': footer.clean_social_links,
            'copyright_text': footer.clean_copyright}
DEFAULTS = {'show_account_links': True, 'features': [], 'social_links': {}, 'show_contact': False,
            'show_payment_methods': True, 'copyright_text': ''}


class StaleFooterError(ConflictError):
    message = gettext_lazy('The footer was changed by someone else. Reload to see it; '
                           'your changes have not been saved.')


def cache_key(version=None):
    # The schema keeps stores apart; the version changes on every save, so other workers never serve stale data.
    return 'store-footer:{}:{}'.format(connection.schema_name, version or 'none')


def serialize_footer(row):
    """What the footer page shows. `version` is None until the footer is first saved."""
    if row is None:
        return dict(copy.deepcopy(DEFAULTS), version=None)
    return dict({name: copy.deepcopy(getattr(row, name)) for name in FIELDS}, version=row.version)


def _clean(data):
    """The editable fields present in `data`, cleaned. Raises InvalidData with every field's error."""
    changes, errors = {}, {}
    for name in FIELDS:
        if name not in data:
            continue
        value = data[name]
        if name in BOOLEAN_FIELDS:
            if isinstance(value, bool):
                changes[name] = value
            else:
                errors[name] = [_('Send true or false.')]
            continue
        try:
            changes[name] = CLEANERS[name](value)
        except ValidationError as error:
            errors[name] = error.messages
    if errors:
        raise InvalidData(errors)
    return changes


def save_footer(data, user):
    """Create the footer settings (when data['version'] is None) or update them. Returns the saved row."""
    _require_staff(user)
    changes = _clean(data)
    version = data.get('version')
    with transaction.atomic():
        row = FooterSettings.objects.select_for_update().filter(pk=FooterSettings.SINGLETON_PK).first()
        if version is None:
            if row is not None:
                raise StaleFooterError()
            row, action, changed = FooterSettings(pk=FooterSettings.SINGLETON_PK), 'footer_created', list(changes)
        else:
            if row is None or version != row.version:
                raise StaleFooterError()
            action = 'footer_updated'
            changed = [name for name, value in changes.items() if getattr(row, name) != value]
            if not changed:
                return row
        for name, value in changes.items():
            setattr(row, name, value)
        try:
            with transaction.atomic():
                row.save(force_insert=action == 'footer_created')
        except IntegrityError:
            # Another staff user created the footer settings at the same moment.
            raise StaleFooterError()
    audit(action, user, changed)
    return row


def storefront_footer():
    """The footer settings for templates, with `social` as [{key, label, icon, url}] in display order. Stored
    JSON that fails the rules (for example after a manual database edit) drops only that block, with a warning."""
    updated_at = (FooterSettings.objects.filter(pk=FooterSettings.SINGLETON_PK)
                  .values_list('updated_at', flat=True).first())
    key = cache_key(updated_at.isoformat() if updated_at is not None else None)
    data = cache.get(key)
    if data is not None:
        return data
    data = serialize_footer(FooterSettings.current())
    del data['version']
    for name in ('features', 'social_links'):
        try:
            data[name] = CLEANERS[name](data[name])
        except ValidationError:
            logger.warning('store footer: stored %s skipped as invalid schema=%s', name, connection.schema_name)
            data[name] = copy.deepcopy(DEFAULTS[name])
    data['social'] = [{'key': network, 'label': label, 'icon': icon, 'url': data['social_links'][network]}
                      for network, label, icon in footer.SOCIAL_NETWORKS if network in data['social_links']]
    cache.set(key, data, CACHE_TIMEOUT)
    return data
