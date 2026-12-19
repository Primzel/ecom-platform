from django.db import migrations
from django_tenants.utils import get_public_schema_name

KEYS = ('integrations.catalog', 'integrations.custom_scripts')


def forwards(apps, schema_editor):
    if schema_editor.connection.schema_name != get_public_schema_name():
        return
    from apps.subscriptions.sync import sync_entitlements
    Entitlement = apps.get_model('subscriptions', 'Entitlement')
    Tier = apps.get_model('subscriptions', 'Tier')
    TierEntitlement = apps.get_model('subscriptions', 'TierEntitlement')
    # The rows must exist before they can be switched on; post_migrate would create them too late.
    sync_entitlements(Entitlement, Tier, TierEntitlement)
    TierEntitlement.objects.filter(tier__slug='legacy', entitlement__key__in=KEYS).update(enabled=True)


class Migration(migrations.Migration):
    dependencies = [('subscriptions', '0005_event_fallback_changed')]
    operations = [migrations.RunPython(forwards, migrations.RunPython.noop)]
