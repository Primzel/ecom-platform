"""Helpers for mail tests. All data is obviously fake: ACME-TEST, example.test, documentation address ranges."""
import datetime
import socket

from django.test import override_settings
from django_tenants.utils import get_tenant_domain_model, get_tenant_model, schema_context

from apps.dashboard.configurable_menu.tests.utils import TenantTestCase, make_user  # noqa: F401

HOST = 'smtp.example.test'
PUBLIC_ADDRESS = '198.51.100.7'
SECRET = 'ACME-TEST-pass'
OTHER_SCHEMA = 'acme_test_mail_b'


def override(test, **values):
    """override_settings for one test. Class-level @override_settings is ignored by django-tenants' TenantTestCase
    (its setUpClass doesn't call super()), so tests apply overrides in setUp instead."""
    patcher = override_settings(**values)
    patcher.enable()
    test.addCleanup(patcher.disable)


def infos(*addresses, port=587):
    result = []
    for address in addresses:
        if ':' in address:
            result.append((socket.AF_INET6, socket.SOCK_STREAM, 6, '', (address, port, 0, 0)))
        else:
            result.append((socket.AF_INET, socket.SOCK_STREAM, 6, '', (address, port)))
    return result


def platform_row(**fields):
    from apps.mail.models import PlatformMailSettings
    values = {'enabled': True, 'host': 'relay.example.test', 'port': 587, 'security': 'starttls',
              'username': 'acme-test-platform', 'password': SECRET, 'default_from_email': 'platform@example.test'}
    values.update(fields)
    with schema_context('public'):
        PlatformMailSettings.objects.update_or_create(pk=1, defaults=values)
        return PlatformMailSettings.objects.get(pk=1)


def store_row(**fields):
    from apps.dashboard.settings.models import StoreMailSettings
    values = {'enabled': True, 'host': HOST, 'port': 587, 'security': 'starttls', 'username': 'acme-test-store',
              'password': SECRET}
    values.update(fields)
    StoreMailSettings.objects.update_or_create(pk=1, defaults=values)
    return StoreMailSettings.objects.get(pk=1)


def create_other_tenant():
    with schema_context('public'):
        tenant = get_tenant_model()(schema_name=OTHER_SCHEMA, name='ACME-TEST Mail B',
                                    paid_until=datetime.date(2099, 1, 1), on_trial=False)
        tenant.save(verbosity=0)  # creates and migrates the schema
        get_tenant_domain_model().objects.create(domain='acme-test-mail-b.example.test', tenant=tenant,
                                                 is_primary=True)
    return tenant


def drop_other_tenant():
    with schema_context('public'):
        tenant = get_tenant_model().objects.filter(schema_name=OTHER_SCHEMA).first()
        if tenant:
            tenant.delete(force_drop=True)
