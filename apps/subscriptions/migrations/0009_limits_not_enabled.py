from django.db import migrations
from django_tenants.utils import get_public_schema_name

THEMES_MAX = 'themes.custom_themes_max'
OLD_LABEL, NEW_LABEL = 'Custom themes', 'Custom themes allowed'


def forwards(apps, schema_editor):
    """The Legacy seed (0002) stored enabled=True on limits as well as features. A limit's value ignores `enabled`
    (EntitlementValue.value), but the admin refuses it ("A limit is not switched on or off"), so the Legacy tier
    could not be saved. Clearing it changes no store's limits.

    The custom-themes limit shared its label with the custom-themes feature; rename it unless an admin already did."""
    if schema_editor.connection.schema_name != get_public_schema_name():
        return
    TierEntitlement = apps.get_model('subscriptions', 'TierEntitlement')
    Entitlement = apps.get_model('subscriptions', 'Entitlement')
    TierEntitlement.objects.filter(entitlement__kind='limit', enabled=True).update(enabled=False)
    Entitlement.objects.filter(key=THEMES_MAX, label=OLD_LABEL).update(label=NEW_LABEL)


class Migration(migrations.Migration):
    dependencies = [('subscriptions', '0008_custom_themes_legacy')]
    operations = [migrations.RunPython(forwards, migrations.RunPython.noop)]
