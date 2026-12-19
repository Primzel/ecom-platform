from django.contrib.auth import get_user_model
from django.core.cache import cache
from django.db import connection
from django_tenants.utils import get_tenant_domain_model
from oscar.core.loading import get_model

USAGE_TTL = 60


def _products(tenant):
    Product = get_model('catalogue', 'Product')
    return Product.objects.exclude(structure=Product.CHILD).count()


def _categories(tenant):
    return get_model('catalogue', 'Category').objects.count()


def _staff(tenant):
    return get_user_model().objects.filter(is_staff=True, is_active=True).count()


def _domains(tenant):
    return get_tenant_domain_model().objects.filter(tenant_id=tenant.pk, is_primary=False).count()


_COUNTERS = {
    'catalogue.max_products': _products,
    'catalogue.max_categories': _categories,
    'staff.max_users': _staff,
    'domains.max_custom': _domains,
}
COUNTED_LIMITS = tuple(_COUNTERS)


def _require_current_schema(tenant):
    if tenant.schema_name != connection.schema_name:
        raise ValueError('usage counts must be read in the tenant\'s own schema')


def count_usage(tenant, key):
    """Current count for a limit, read from the current schema. Not cached (used by guards)."""
    if key != 'domains.max_custom':  # domain counter filters by tenant_id on a public-schema table
        _require_current_schema(tenant)
    return _COUNTERS[key](tenant)


def usage_for(tenant):
    _require_current_schema(tenant)
    key = 'entitlements:usage:{}'.format(tenant.schema_name)
    usage = cache.get(key)
    if usage is None:
        usage = {name: count_usage(tenant, name) for name in COUNTED_LIMITS}
        cache.set(key, usage, USAGE_TTL)
    return usage


def limit_rows(tenant, entitlements):
    from apps.subscriptions import registry
    used = usage_for(tenant)
    rows = []
    for key in COUNTED_LIMITS:
        limit_value = entitlements.limit(key)
        count = used.get(key, 0)
        if limit_value is None:
            percent = 0
        elif limit_value == 0:
            percent = 100 if count else 0
        else:
            percent = min(100, count * 100 // limit_value)
        # A limit of 0 with nothing used is "not in your plan", not a warning.
        warn = limit_value is not None and (count > limit_value or (limit_value > 0 and percent >= 80))
        rows.append({'key': key, 'label': registry.get(key).label, 'used': count, 'limit': limit_value,
                     'percent': percent, 'warn': warn})
    return rows


def feature_groups(entitlements):
    from apps.subscriptions import registry
    groups = {}
    for d in registry.all_definitions():
        if d.kind == registry.FEATURE:
            groups.setdefault(d.group, []).append(
                {'key': d.key, 'label': d.label, 'enabled': entitlements.has_feature(d.key)})
    return list(groups.items())


def banner_for(tenant, entitlements):
    from django.utils.formats import date_format
    from django.utils.translation import gettext as _

    from apps.subscriptions import status
    from apps.subscriptions.models import SubscriptionSettings
    state = entitlements.status
    if state == status.SUSPENDED:
        return {'level': 'danger', 'message': _('Your store is suspended. Contact support to restore it.')}
    if state == status.EXPIRED:
        return {'level': 'danger',
                'message': _('Your plan has expired; you are on the %(tier)s plan.') % {'tier': entitlements.tier_name}}
    if state == status.GRACE:
        return {'level': 'warning', 'message': _('Your plan ended on %(end)s. Features will be reduced on %(grace)s.') % {
            'end': date_format(entitlements.current_period_end), 'grace': date_format(entitlements.grace_until)}}
    if state == status.TRIAL:
        return {'level': 'info', 'message': _('You are on a free trial of the %(tier)s plan until %(end)s.') % {
            'tier': entitlements.tier_name, 'end': date_format(entitlements.current_period_end)}}
    if state == status.ACTIVE and entitlements.current_period_end:
        days_left = (entitlements.current_period_end - status.today()).days
        if days_left <= SubscriptionSettings.load().alert_days_before_end:
            return {'level': 'info', 'message': _('Your plan ends in %(days)s days (on %(end)s).') % {
                'days': days_left, 'end': date_format(entitlements.current_period_end)}}
    for row in limit_rows(tenant, entitlements):
        if row['warn']:
            return {'level': 'warning', 'message': _("You've used %(used)s of %(limit)s %(label)s on your plan.") % {
                'used': row['used'], 'limit': row['limit'], 'label': row['label'].lower()}}
    return None
