"""Reads and writes for storefront integrations. Views stay thin; every rule lives here.

Every write: checks the user's permission (again, after the view), the store's entitlement, and the version the
page last saw (409 on mismatch); validates; bumps the version; records an IntegrationEvent; clears the cache.
"""
import hashlib
import logging
from dataclasses import dataclass
from types import MappingProxyType

from django.core.cache import cache
from django.core.exceptions import PermissionDenied, ValidationError
from django.db import IntegrityError, connection, transaction
from django.db.models import F
from django.utils.translation import gettext as _, gettext_lazy
from django_tenants.utils import get_public_schema_name

from apps.dashboard.ajax import ActionError, ConflictError, InvalidData
from apps.dashboard.integrations import catalog, validators, zones
from apps.dashboard.integrations.constants import (CONSENT_CATEGORIES, FEATURE_CATALOG, FEATURE_SCRIPTS, KIND_INLINE,
                                                   KIND_SRC, KINDS, MAX_SCRIPTS, PERM_INTEGRATIONS, PERM_SCRIPTS,
                                                   PLACEMENTS)
from apps.dashboard.integrations.models import (ConsentSettings, CustomScript, Integration, IntegrationEvent,
                                                IntegrationsState)
from apps.subscriptions.guards import FeatureDisabled, require_feature
from apps.subscriptions.resolver import has_feature

audit_logger = logging.getLogger('primzel.audit')
logger = logging.getLogger('primzel.integrations')

CACHE_SECONDS = 300
SCRIPT_FIELDS = ('name', 'placement', 'kind', 'code', 'src_url', 'allowed_hosts', 'consent_category', 'enabled')


class StaleError(ConflictError):
    message = gettext_lazy('Changed by someone else. Reload to see their version; your changes were not saved.')


# ---------- audit and checks ----------

def _record(action, user, object_type, object_id='', **details):
    user_id = getattr(user, 'pk', None)
    IntegrationEvent.objects.create(action=action, object_type=object_type, object_id=str(object_id),
                                    actor_user_id=user_id, details=details)
    audit_logger.info('integrations_audit action=%s object=%s:%s user_id=%s schema=%s', action, object_type,
                      object_id or '-', user_id, connection.schema_name)


def record_denial(user, object_type, **details):
    """Audit a denial made outside services (URL or view layer). Details must never carry user input."""
    _record('denied', user, object_type, '', **details)


def require(user, perm):
    """Data-layer authorisation, in addition to the views': deny unless active staff with the permission."""
    allowed = (user is not None and user.is_authenticated and user.is_active and user.is_staff
               and user.has_perm(perm))
    if not allowed:
        _record('denied', user if getattr(user, 'is_authenticated', False) else None, 'permission', '',
                permission=perm)
        raise PermissionDenied


def _require_feature(user, key):
    """Entitlement check that audits the denial (IntegrationEvent plus primzel.audit line) before re-raising."""
    try:
        require_feature(connection.tenant, key)
    except FeatureDisabled:
        _record('denied', user, 'feature', '', feature=key)
        raise


def _parse_version(value):
    if value is None or value == '':
        return None
    if isinstance(value, int) and not isinstance(value, bool):
        return value
    if isinstance(value, str) and value.isascii() and value.isdigit():
        return int(value)
    raise StaleError()


def _check_version(obj, version):
    """`obj` is None when no row exists yet; then the page must not have sent a version."""
    version = _parse_version(version)
    if obj is None:
        if version is not None:
            raise StaleError()
    elif version != obj.version:
        raise StaleError()


def _sha256(text):
    return hashlib.sha256((text or '').encode('utf-8')).hexdigest()


def cache_key():
    return 'integrations:v1:{}'.format(connection.schema_name)


def _bump_generation():
    """Mark every worker's cached config stale. Call inside the write's transaction, so a rolled-back write
    leaves the generation (and so every cache entry) as it was."""
    IntegrationsState.objects.update_or_create(pk=1, defaults={'generation': F('generation') + 1},
                                               create_defaults={'generation': 1})


def _generation():
    return IntegrationsState.objects.filter(pk=1).values_list('generation', flat=True).first() or 0


def _invalidate():
    cache.delete(cache_key())


def _invalidate_after_commit():
    """Drop this worker's own entry now and again on commit. Not needed for correctness (the generation is), but
    it frees the entry at once and covers a read in this process between the write and the commit."""
    _invalidate()
    transaction.on_commit(_invalidate)


def _changed(obj, values):
    return sorted(name for name, value in values.items() if obj.pk is None or getattr(obj, name) != value)


# ---------- catalog integrations ----------

def save_integration(provider_key, data, version, user):
    require(user, PERM_INTEGRATIONS)
    _require_feature(user, FEATURE_CATALOG)
    provider = catalog.get(provider_key)
    if provider is None:
        raise Integration.DoesNotExist
    if provider.custom_code:  # e.g. GTM: its container runs arbitrary JavaScript, so it is treated as custom code
        require(user, PERM_SCRIPTS)
        _require_feature(user, FEATURE_SCRIPTS)
    enabled = bool(data.get('enabled'))
    submitted = data.get('config') if isinstance(data.get('config'), dict) else {}
    raw = {field.name: submitted.get(field.name, '') for field in provider.fields}
    if enabled or any(raw.values()):
        try:
            config = validators.validate_provider_config(provider, raw)
        except ValidationError as error:
            raise InvalidData(error.message_dict)
    else:
        config = {}
    try:
        with transaction.atomic():
            obj = Integration.objects.select_for_update().filter(provider=provider.key).first()
            _check_version(obj, version)
            obj = obj or Integration(provider=provider.key, version=0)
            fields = _changed(obj, {'enabled': enabled, 'config': config})
            obj.enabled, obj.config, obj.updated_by = enabled, config, user
            obj.version += 1
            obj.save()
            _bump_generation()
            _record('integration_saved', user, 'integration', provider.key, fields=fields)
    except IntegrityError:  # two first saves at once
        raise StaleError()
    _invalidate_after_commit()
    return obj


# ---------- custom scripts ----------

def _clean_script(data):
    errors, cleaned = {}, {}

    def run(field, fn):
        try:
            cleaned[field] = fn()
        except ValidationError as error:
            errors[field] = error.messages

    def choice(field, choices):
        value = data.get(field)
        if value not in dict(choices):
            raise ValidationError(_('Select a valid choice.'))
        return value

    run('name', lambda: validators.validate_name(data.get('name')))
    run('placement', lambda: choice('placement', PLACEMENTS))
    run('kind', lambda: choice('kind', KINDS))
    run('consent_category', lambda: choice('consent_category', CONSENT_CATEGORIES))
    kind = cleaned.get('kind')
    run('allowed_hosts', lambda: validators.validate_hosts(data.get('allowed_hosts', []), required=kind == KIND_SRC))
    if kind == KIND_INLINE:
        run('code', lambda: validators.validate_code(data.get('code')))
        cleaned['src_url'] = ''
    elif kind == KIND_SRC:
        cleaned['code'] = ''
        if 'allowed_hosts' in cleaned:
            run('src_url', lambda: validators.validate_src_url(data.get('src_url'), cleaned['allowed_hosts']))
    cleaned['enabled'] = bool(data.get('enabled'))
    if errors:
        raise InvalidData(errors)
    return cleaned


def _check_acknowledged(acknowledged):
    if not acknowledged:
        raise InvalidData({'acknowledge': [_('Confirm that you understand this code runs in shoppers\' browsers.')]})


def _script_write_checks(user, data, acknowledged):
    require(user, PERM_SCRIPTS)
    _require_feature(user, FEATURE_SCRIPTS)
    cleaned = _clean_script(data)
    _check_acknowledged(acknowledged)
    return cleaned


def create_script(data, user, acknowledged):
    cleaned = _script_write_checks(user, data, acknowledged)
    with transaction.atomic():
        # Per-tenant advisory lock held until commit: row locks can't serialize creates (with no rows nothing is
        # locked, and Postgres won't re-count rows inserted after the snapshot), so concurrent creates queue here.
        with connection.cursor() as cursor:
            cursor.execute('SELECT pg_advisory_xact_lock(hashtext(%s))',
                           ['integrations-scripts:' + connection.schema_name])
        if CustomScript.objects.count() >= MAX_SCRIPTS:
            raise ActionError(_('A store can have at most %(max)s custom scripts.') % {'max': MAX_SCRIPTS})
        script = CustomScript(updated_by=user, version=1, **cleaned)
        script.save()
        _bump_generation()
        _record('script_created', user, 'script', script.pk, fields=sorted(cleaned),
                content_sha256=_sha256(script.code or script.src_url))
    _invalidate_after_commit()
    return script


def update_script(script_id, version, data, user, acknowledged):
    cleaned = _script_write_checks(user, data, acknowledged)
    with transaction.atomic():
        script = CustomScript.objects.select_for_update().get(pk=script_id)
        _check_version(script, version)
        fields = _changed(script, cleaned)
        for name, value in cleaned.items():
            setattr(script, name, value)
        script.updated_by = user
        script.version += 1
        script.save()
        _bump_generation()
        _record('script_updated', user, 'script', script.pk, fields=fields,
                content_sha256=_sha256(script.code or script.src_url))
    _invalidate_after_commit()
    return script


def delete_script(script_id, version, user):
    require(user, PERM_SCRIPTS)
    _require_feature(user, FEATURE_SCRIPTS)
    with transaction.atomic():
        script = CustomScript.objects.select_for_update().get(pk=script_id)
        _check_version(script, version)
        digest = _sha256(script.code or script.src_url)
        script.delete()
        _bump_generation()
        _record('script_deleted', user, 'script', script_id, content_sha256=digest)
    _invalidate_after_commit()


# ---------- consent ----------

def save_consent(data, version, user):
    require(user, PERM_INTEGRATIONS)
    _require_feature(user, FEATURE_CATALOG)
    errors, cleaned = {}, {'banner_enabled': bool(data.get('banner_enabled'))}
    for field, fn in (('banner_text', validators.validate_banner_text),
                      ('privacy_url', validators.validate_privacy_url)):
        try:
            cleaned[field] = fn(data.get(field))
        except ValidationError as error:
            errors[field] = error.messages
    if errors:
        raise InvalidData(errors)
    try:
        with transaction.atomic():
            obj = ConsentSettings.objects.select_for_update().filter(pk=1).first()
            _check_version(obj, version)
            obj = obj or ConsentSettings(pk=1, version=0, consent_version=1)
            fields = _changed(obj, cleaned)
            for name, value in cleaned.items():
                setattr(obj, name, value)
            if data.get('reprompt') and obj.version:
                obj.consent_version += 1
                fields.append('consent_version')
            obj.updated_by = user
            obj.version += 1
            obj.save()
            _bump_generation()
            _record('consent_saved', user, 'consent', 1, fields=fields)
    except IntegrityError:
        raise StaleError()
    _invalidate_after_commit()
    return obj


# ---------- storefront reads ----------

def _safe_privacy_url(url):
    try:
        return validators.validate_privacy_url(url)
    except ValidationError:
        logger.warning('privacy_url_skipped schema=%s', connection.schema_name)
        return ''


def _consent_dict(consent):
    # No saved row: '' stands for the default text, which the template tag translates per request. Caching the
    # translated text would serve the first visitor's language to everyone.
    banner_text = str(consent.banner_text) if consent.pk is not None else ''
    return {'banner_enabled': consent.banner_enabled, 'banner_text': banner_text,
            'privacy_url': _safe_privacy_url(consent.privacy_url), 'consent_version': consent.consent_version}


def stored_config():
    """Enabled rows for this store, cached per schema. Not yet filtered by entitlement or zone.

    The cache is per process, so an entry is used only while the store's generation (one primary-key read per
    call) still equals the one it was built from. The generation is read before the rows, so an entry is never
    older than its generation.
    """
    key = cache_key()
    generation = _generation()
    cached = cache.get(key)
    if isinstance(cached, tuple) and len(cached) == 2 and cached[0] == generation:
        return cached[1]
    value = {
        'integrations': [{'id': row.pk, 'provider': row.provider, 'config': row.config}
                         for row in Integration.objects.filter(enabled=True).order_by('provider')],
        'scripts': [{'id': s.pk, 'placement': s.placement, 'kind': s.kind, 'code': s.code, 'src_url': s.src_url,
                     'allowed_hosts': s.allowed_hosts, 'consent_category': s.consent_category}
                    for s in CustomScript.objects.filter(enabled=True).order_by('display_order', 'pk')],
        'consent': _consent_dict(ConsentSettings.current()),
    }
    cache.set(key, (generation, value), CACHE_SECONDS)
    return value


@dataclass(frozen=True)
class ActiveTags:
    integrations: tuple  # of (Provider, validated config dict)
    scripts: tuple       # of script dicts
    consent: dict

    @property
    def has_any(self):
        return bool(self.integrations or self.scripts)


EMPTY_TAGS = ActiveTags((), (), MappingProxyType(_consent_dict(ConsentSettings())))


def _valid_script(row):
    if row['placement'] not in dict(PLACEMENTS) or row['consent_category'] not in dict(CONSENT_CATEGORIES):
        raise ValidationError('placement or consent category')
    hosts = validators.validate_hosts(row['allowed_hosts'], required=row['kind'] == KIND_SRC)
    if row['kind'] == KIND_INLINE:
        validators.validate_code(row['code'])
    elif row['kind'] == KIND_SRC:
        validators.validate_src_url(row['src_url'], hosts)
    else:
        raise ValidationError('kind')
    return dict(row, allowed_hosts=hosts)


def active_tags(tenant, zone):
    """What may render on a page of this zone: entitlement, zone and a fresh validation of every row."""
    if tenant is None or tenant.schema_name == get_public_schema_name() or zone not in (zones.GENERAL, zones.CHECKOUT):
        return EMPTY_TAGS
    if tenant.schema_name != connection.schema_name:
        logger.warning('active_tags_schema_mismatch tenant=%s connection=%s', tenant.schema_name,
                       connection.schema_name)
        return EMPTY_TAGS
    data = stored_config()
    integrations, scripts = [], []
    if has_feature(tenant, FEATURE_CATALOG):
        scripts_on = has_feature(tenant, FEATURE_SCRIPTS)
        for row in data['integrations']:
            provider = catalog.get(row['provider'])
            if provider is not None and (not provider.allowed_in(zone) or (provider.custom_code and not scripts_on)):
                continue
            try:
                if provider is None:
                    raise ValidationError('unknown provider')
                integrations.append((provider, validators.validate_provider_config(provider, row['config'])))
            except ValidationError:
                logger.warning('integration_skipped id=%s schema=%s', row['id'], connection.schema_name)
    if zone == zones.GENERAL and has_feature(tenant, FEATURE_SCRIPTS):
        for row in data['scripts']:
            try:
                scripts.append(_valid_script(row))
            except ValidationError:
                logger.warning('custom_script_skipped id=%s schema=%s', row['id'], connection.schema_name)
    return ActiveTags(tuple(integrations), tuple(scripts), data['consent'])
