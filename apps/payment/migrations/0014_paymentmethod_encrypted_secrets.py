from django.db import migrations

import apps.payment.crypto


class Migration(migrations.Migration):
    dependencies = [('payment', '0013_encrypt_paymentmethod_secrets')]

    operations = [
        migrations.AlterModelOptions(
            name='paymentmethod',
            options={'permissions': [('view_payments_dashboard', 'Can view the payments dashboard')]},
        ),
        migrations.AlterField('paymentmethod', 'secret_key',
                              apps.payment.crypto.EncryptedTextField(help_text='Secret key')),
        migrations.AlterField('paymentmethod', 'signing_secret_key',
                              apps.payment.crypto.EncryptedTextField(blank=True, null=True,
                                                                     help_text='Signing secret key')),
    ]
