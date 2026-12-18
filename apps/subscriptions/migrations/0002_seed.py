import datetime

from django.db import migrations
from django_tenants.utils import get_public_schema_name

FREE_VALUES = {
    'payments.gateway.cod': {'enabled': True},
    'catalogue.max_products': {'limit': 25},
    'catalogue.max_categories': {'limit': 10},
    'staff.max_users': {'limit': 2},
    'domains.max_custom': {'limit': 0},
}


def forwards(apps, schema_editor):
    if schema_editor.connection.schema_name != get_public_schema_name():
        return
    # Deliberately uses the current registry and sync rather than a frozen copy: keys added
    # later are synced by the post_migrate hook anyway.
    from apps.subscriptions import registry
    from apps.subscriptions.sync import sync_entitlements
    Entitlement = apps.get_model('subscriptions', 'Entitlement')
    Tier = apps.get_model('subscriptions', 'Tier')
    TierEntitlement = apps.get_model('subscriptions', 'TierEntitlement')
    TenantSubscription = apps.get_model('subscriptions', 'TenantSubscription')
    SubscriptionEvent = apps.get_model('subscriptions', 'SubscriptionEvent')
    Tenant = apps.get_model('multitenancy', 'Tenant')

    legacy, _ = Tier.objects.get_or_create(slug='legacy', defaults={
        'name': 'Legacy', 'description': 'Everything on, no limits. For stores that existed before tiers.',
        'is_public': False, 'display_order': 100})
    free, _ = Tier.objects.get_or_create(slug='free', defaults={
        'name': 'Free', 'description': 'Fallback for stores whose subscription has ended.',
        'is_fallback': True, 'display_order': 0})
    sync_entitlements(Entitlement, Tier, TierEntitlement)

    for d in registry.all_definitions():
        TierEntitlement.objects.filter(tier=legacy, entitlement__key=d.key).update(
            enabled=True, unlimited=d.kind == registry.LIMIT, limit=0)
        values = {'enabled': False, 'limit': 0, 'unlimited': False}
        values.update(FREE_VALUES.get(d.key, {}))
        TierEntitlement.objects.filter(tier=free, entitlement__key=d.key).update(**values)

    today = datetime.date.today()
    for tenant in Tenant.objects.exclude(schema_name=get_public_schema_name()):
        if TenantSubscription.objects.filter(tenant=tenant).exists():
            continue
        period_end = tenant.paid_until if tenant.paid_until and tenant.paid_until >= today \
            else today + datetime.timedelta(days=30)
        TenantSubscription.objects.create(tenant=tenant, tier=legacy, current_period_end=period_end,
                                          grace_until=period_end + datetime.timedelta(days=7))
        SubscriptionEvent.objects.create(tenant=tenant, action='migrated', actor_label='migration',
                                         details={'new_tier': 'legacy', 'current_period_end': period_end.isoformat()})


class Migration(migrations.Migration):
    dependencies = [('subscriptions', '0001_initial')]
    operations = [migrations.RunPython(forwards, migrations.RunPython.noop)]
