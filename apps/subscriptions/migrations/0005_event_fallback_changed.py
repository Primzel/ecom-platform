from django.db import migrations, models


class Migration(migrations.Migration):
    """Adds the 'fallback_changed' choice. Choices are not stored in the database: no SQL runs."""

    dependencies = [
        ('subscriptions', '0004_public_auth_tables'),
    ]

    operations = [
        migrations.AlterField(
            model_name='subscriptionevent',
            name='action',
            field=models.CharField(choices=[('migrated', 'migrated'), ('created', 'created'),
                                            ('tier_changed', 'tier_changed'), ('renewed', 'renewed'),
                                            ('grace_extended', 'grace_extended'), ('suspended', 'suspended'),
                                            ('unsuspended', 'unsuspended'), ('override_set', 'override_set'),
                                            ('override_removed', 'override_removed'),
                                            ('tier_edited', 'tier_edited'),
                                            ('fallback_changed', 'fallback_changed')], max_length=30),
        ),
    ]
