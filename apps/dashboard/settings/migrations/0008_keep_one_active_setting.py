"""Each store keeps one active settings row: the newest active one, else the newest row. No rows are deleted.
Also resets logo sizes the thumbnail library can't use. Runs before 0009 adds the one-active-row constraint."""
import re

from django.db import migrations

# A frozen copy of models.parse_logo_size's rule, so later model changes can't change this migration.
LOGO_SIZE = re.compile(r'([0-9]{2,3})x([0-9]{2,3})')
DEFAULT_LOGO_SIZE = '100x100'


def valid_logo_size(value):
    match = LOGO_SIZE.fullmatch(value or '')
    return match is not None and all(16 <= int(side) <= 600 for side in match.groups())


def keep_one_active(apps, schema_editor):
    rows = apps.get_model('settings', 'Setting')._default_manager
    keep = rows.filter(is_active=True).order_by('-id').first() or rows.order_by('-id').first()
    if keep is not None:
        rows.exclude(pk=keep.pk).filter(is_active=True).update(is_active=False)
        rows.filter(pk=keep.pk).update(is_active=True)
    invalid = [pk for pk, size in rows.values_list('pk', 'logo_size') if not valid_logo_size(size)]
    if invalid:
        rows.filter(pk__in=invalid).update(logo_size=DEFAULT_LOGO_SIZE)
        # A count only: no store names or values.
        print('\n  settings: reset {} invalid logo size(s) to {}'.format(len(invalid), DEFAULT_LOGO_SIZE))


class Migration(migrations.Migration):

    dependencies = [
        ('settings', '0007_setting_store_phone_number'),
    ]

    operations = [
        migrations.RunPython(keep_one_active, migrations.RunPython.noop),
    ]
