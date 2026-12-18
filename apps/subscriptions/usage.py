from django.contrib.auth import get_user_model
from django.core.cache import cache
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


def count_usage(tenant, key):
    """Current count for a limit, read from the current schema. Not cached (used by guards)."""
    return _COUNTERS[key](tenant)


def usage_for(tenant):
    key = 'entitlements:usage:{}'.format(tenant.schema_name)
    usage = cache.get(key)
    if usage is None:
        usage = {name: count_usage(tenant, name) for name in COUNTED_LIMITS}
        cache.set(key, usage, USAGE_TTL)
    return usage
