from django.db import migrations, models


class Migration(migrations.Migration):
    dependencies = [('payment', '0011_paymentmethod_charges')]

    operations = [
        migrations.AlterField('paymentmethod', 'secret_key', models.TextField(help_text='Secret key')),
        migrations.AlterField('paymentmethod', 'signing_secret_key',
                              models.TextField(blank=True, null=True, help_text='Signing secret key')),
    ]
