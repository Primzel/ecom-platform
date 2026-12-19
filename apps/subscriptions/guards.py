import logging

from django.core.exceptions import PermissionDenied, ValidationError
from django.utils.translation import gettext as _

from apps.subscriptions import registry, resolver
from apps.subscriptions.usage import count_usage

logger = logging.getLogger('primzel.subscriptions')


class FeatureDisabled(PermissionDenied):
    def __init__(self, key):
        super().__init__(key)
        self.key = key


class LimitReached(ValidationError):
    def __init__(self, key, limit_value):
        definition = registry.get(key)
        label = definition.label.lower() if definition else key
        super().__init__(_("You've reached your plan's limit of %(limit)s %(label)s. Upgrade to add more.")
                         % {'limit': limit_value, 'label': label})
        self.key = key
        self.limit_value = limit_value


def require_feature(tenant, key):
    if not resolver.has_feature(tenant, key):
        logger.info('feature_blocked key=%s schema=%s', key, tenant.schema_name)
        raise FeatureDisabled(key)


def check_can_create(tenant, key):
    limit_value = resolver.get_limit(tenant, key)
    if limit_value is None:
        return
    if count_usage(tenant, key) >= limit_value:
        logger.info('limit_blocked key=%s schema=%s', key, tenant.schema_name)
        raise LimitReached(key, limit_value)
