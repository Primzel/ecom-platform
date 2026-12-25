from django.db import migrations
from django_tenants.utils import get_public_schema_name

KEYS = ('themes.custom_themes', 'themes.custom_themes_max', 'themes.custom_theme_versions_kept',
        'themes.custom_theme_max_bytes', 'themes.custom_theme_uploads_per_hour')


def forwards(apps, schema_editor):
    if schema_editor.connection.schema_name != get_public_schema_name():
        return
    from apps.subscriptions.sync import sync_entitlements
    Entitlement = apps.get_model('subscriptions', 'Entitlement')
    Tier = apps.get_model('subscriptions', 'Tier')
    TierEntitlement = apps.get_model('subscriptions', 'TierEntitlement')
    # The rows must exist before they can be set; post_migrate would create them too late.
    sync_entitlements(Entitlement, Tier, TierEntitlement)
    # Existing stores stay off. Limits keep their registry default (0, not unlimited). Tiers are switched on by hand.
    TierEntitlement.objects.filter(tier__slug='legacy', entitlement__key__in=KEYS).update(
        enabled=False, unlimited=False, limit=0)


class Migration(migrations.Migration):
    dependencies = [('subscriptions', '0007_entitlements_version')]
    operations = [migrations.RunPython(forwards, migrations.RunPython.noop)]
