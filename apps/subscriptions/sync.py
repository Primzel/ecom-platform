from apps.subscriptions import registry


def default_row_values(definition):
    if definition.kind == registry.FEATURE:
        return {'enabled': definition.default, 'limit': 0, 'unlimited': False}
    if definition.default is None:
        return {'enabled': False, 'limit': 0, 'unlimited': True}
    return {'enabled': False, 'limit': definition.default, 'unlimited': False}


def sync_entitlements(entitlement_model=None, tier_model=None, value_model=None):
    """Copy the registry into the Entitlement table and give every tier a row for every active key.

    Labels, descriptions and order are only set when a key is created, so admin edits stay.
    Keys no longer in the registry are deactivated, never deleted.
    """
    if entitlement_model is None:
        from apps.subscriptions.models import Entitlement as entitlement_model, Tier as tier_model, \
            TierEntitlement as value_model
    result = {'created': 0, 'updated': 0, 'deactivated': 0, 'rows': 0}
    definitions = registry.all_definitions()
    by_key = {}
    for d in definitions:
        obj, created = entitlement_model.objects.get_or_create(
            key=d.key, defaults={'kind': d.kind, 'label': d.label, 'group': d.group,
                                 'display_order': d.display_order, 'description': d.description})
        if not created and (obj.kind != d.kind or obj.group != d.group or not obj.is_active):
            obj.kind, obj.group, obj.is_active = d.kind, d.group, True
            obj.save(update_fields=['kind', 'group', 'is_active'])
            result['updated'] += 1
        result['created'] += int(created)
        by_key[d.key] = (obj, d)
    result['deactivated'] = (entitlement_model.objects.filter(is_active=True)
                             .exclude(key__in=list(by_key)).update(is_active=False))
    for tier in tier_model.objects.all():
        for obj, d in by_key.values():
            _, created = value_model.objects.get_or_create(tier=tier, entitlement=obj,
                                                           defaults=default_row_values(d))
            result['rows'] += int(created)
    return result


def sync_on_migrate(**kwargs):
    from django.db import connection
    from django_tenants.utils import get_public_schema_name
    if connection.schema_name == get_public_schema_name():
        sync_entitlements()
