from django.db import migrations


def forwards(apps, schema_editor):
    """Existing items link to their first included category; items without one become hidden
    "/" links so nothing broken appears on the storefront. Keep only one primary menu."""
    MenuItem = apps.get_model('configurable_menu', 'PartnerConfigurableMenuItem')
    Menu = apps.get_model('configurable_menu', 'PartnerConfigurableMenu')
    for item in MenuItem.objects.all():
        first = item.included_categories.order_by('path').first()
        if first is not None:
            item.link_type, item.link_category_id, item.link_url = 'category', first.pk, ''
        else:
            item.link_type, item.link_category_id, item.link_url, item.is_public = 'url', None, '/', False
        item.save(update_fields=['link_type', 'link_category', 'link_url', 'is_public'])

    primaries = list(Menu.objects.filter(is_primary=True).order_by('-updated_at', '-pk').values_list('pk', flat=True))
    if len(primaries) > 1:
        Menu.objects.filter(pk__in=primaries[1:]).update(is_primary=False)


class Migration(migrations.Migration):
    dependencies = [
        ('configurable_menu', '0009_menu_item_links'),
    ]

    # Reverse is a no-op: reversing 0009 drops the new fields again.
    operations = [
        migrations.RunPython(forwards, migrations.RunPython.noop),
    ]
