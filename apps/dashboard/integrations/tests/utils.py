"""Helpers for integrations tests. All data is obviously fake (ACME-TEST)."""
from django.contrib.auth.models import Permission
from django.core.cache import cache

from apps.dashboard.configurable_menu.tests.utils import TenantTestCase, make_user  # noqa: F401


def grant(user, *codenames):
    for codename in codenames:
        user.user_permissions.add(Permission.objects.get(codename=codename, content_type__app_label='integrations'))
    return type(user).objects.get(pk=user.pk)  # fresh instance: Django caches permissions per instance


def manager(username='acme-test-manager'):
    return grant(make_user(username, staff=True), 'manage_integrations')


def scripter(username='acme-test-scripter'):
    return grant(make_user(username, staff=True), 'manage_custom_scripts')


def script_data(**overrides):
    data = {'name': 'ACME-TEST Script', 'placement': 'body_end', 'kind': 'inline',
            'code': "console.log('ACME-TEST');", 'src_url': '', 'allowed_hosts': [],
            'consent_category': 'analytics', 'enabled': True}
    data.update(overrides)
    return data


def set_feature(tenant, key, enabled):
    """Per-store override of one entitlement, then drop cached entitlements and storefront config."""
    from apps.subscriptions.models import Entitlement, TenantEntitlementOverride
    TenantEntitlementOverride.objects.update_or_create(
        tenant=tenant, entitlement=Entitlement.objects.get(key=key),
        defaults={'enabled': enabled, 'limit': 0, 'unlimited': False, 'note': 'ACME-TEST'})
    cache.clear()
