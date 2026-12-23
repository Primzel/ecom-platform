"""Give every store the three messages the eggs theme used to hardcode in its top bar, so storefronts look the same
after this release. The bar is flagged for review: the dashboard asks staff to check the messages are true for
their store. New stores get the same starting point when their schema is created."""
from django.db import migrations

THEME_MESSAGES = [
    'Free shipping for order over 10000',
    'We return money within 7 days',
    'Friendly 24/7 customer support',
]


def copy_theme_messages(apps, schema_editor):
    Bar = apps.get_model('announcements', 'AnnouncementBar')
    Message = apps.get_model('announcements', 'AnnouncementMessage')
    if Bar.objects.filter(pk=1).exists():
        return
    bar = Bar.objects.create(pk=1, needs_review=True)
    Message.objects.bulk_create([Message(bar=bar, text=text, position=position)
                                 for position, text in enumerate(THEME_MESSAGES)])


def remove_unreviewed(apps, schema_editor):
    # Only a bar nobody has saved yet: a store's own messages are never deleted by a rollback.
    apps.get_model('announcements', 'AnnouncementBar').objects.filter(pk=1, needs_review=True).delete()


class Migration(migrations.Migration):

    dependencies = [
        ('announcements', '0001_initial'),
    ]

    operations = [
        migrations.RunPython(copy_theme_messages, remove_unreviewed),
    ]
