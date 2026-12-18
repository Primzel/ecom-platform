import django.core.validators
from django.db import migrations, models

import apps.dashboard.settings.models


class Migration(migrations.Migration):

    dependencies = [
        ('settings', '0008_keep_one_active_setting'),
    ]

    operations = [
        # `objects` is now the default manager.
        migrations.AlterModelManagers(name='setting', managers=[]),
        # Existing rows get the migration time (the schema editor fills auto_now fields).
        migrations.AddField(model_name='setting', name='updated_at', field=models.DateTimeField(auto_now=True)),
        migrations.AlterField(
            model_name='setting', name='logo',
            field=models.ImageField(blank=True, max_length=255,
                                    upload_to=apps.dashboard.settings.models.logo_upload_to,
                                    verbose_name='Store Logo')),
        migrations.AlterField(
            model_name='setting', name='logo_size',
            field=models.CharField(default='100x100', help_text='In pixels, for example 100x100.', max_length=255,
                                   validators=[apps.dashboard.settings.models.validate_logo_size],
                                   verbose_name='Logo size (width × height)')),
        migrations.AlterField(
            model_name='setting', name='store_phone_number',
            field=models.CharField(blank=True, help_text="Shown in the storefront's top bar.", max_length=50,
                                   null=True, validators=[django.core.validators.RegexValidator(
                                       '^[0-9+() .\\-]*\\Z', 'Use digits, spaces and + ( ) - . only.')],
                                   verbose_name='Store support contact number.')),
        migrations.AddConstraint(
            model_name='setting',
            constraint=models.UniqueConstraint(condition=models.Q(('is_active', True)), fields=('is_active',),
                                               name='one_active_setting')),
    ]
