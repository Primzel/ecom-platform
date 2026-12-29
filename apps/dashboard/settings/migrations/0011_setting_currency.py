from django.db import migrations, models

import oscar.core.utils

from apps.dashboard.settings.currency import is_available, validate_currency


def backfill_currency(apps, schema_editor):
    """Each store keeps the currency it already sells in: the one code its stock records and payment methods share.
    A store with mixed currencies, or none, gets the platform default. Runs per tenant schema."""
    Setting = apps.get_model('settings', 'Setting')
    StockRecord = apps.get_model('partner', 'StockRecord')
    PaymentMethod = apps.get_model('payment', 'PaymentMethod')
    codes = set(StockRecord.objects.values_list('price_currency', flat=True).distinct())
    codes |= set(PaymentMethod.objects.values_list('price_currency', flat=True).distinct())
    codes.discard('')
    codes.discard(None)
    if len(codes) == 1:
        code = codes.pop()
        if is_available(code):
            Setting.objects.update(currency=code)
            return
    Setting.objects.update(currency=oscar.core.utils.get_default_currency())


class Migration(migrations.Migration):

    dependencies = [
        ('settings', '0010_footer_settings'),
        ('partner', '0007_auto_20240113_2047'),
        ('payment', '0015_paymentmethod_charges_help_text'),
    ]

    operations = [
        migrations.AddField(
            model_name='setting',
            name='currency',
            field=models.CharField(default=oscar.core.utils.get_default_currency, max_length=3,
                                   validators=[validate_currency],
                                   verbose_name='Store currency'),
        ),
        migrations.RunPython(backfill_currency, migrations.RunPython.noop),
    ]
