from django.db import models
from django.utils.translation import gettext_lazy as _

from oscar.apps.payment.models import *  # noqa isort:skip

from apps.dashboard.settings.currency import store_currency
from apps.payment.crypto import EncryptedTextField


class PaymentMethod(models.Model):
    title = models.CharField(max_length=255)
    payment_gateway = models.ForeignKey('payment_gateways.AvailablePaymentGateway', on_delete=models.DO_NOTHING,
                                        related_name='integrations')
    publishable_key = models.CharField(max_length=1024, blank=False, null=False, help_text=_('Publishable key'))
    secret_key = EncryptedTextField(blank=False, null=False, help_text=_('Secret key'))
    signing_secret_key = EncryptedTextField(help_text=_('Signing secret key'), blank=True, null=True)
    price_currency = models.CharField(
        _("Currency"), max_length=12, default=store_currency)
    currency_factory = models.IntegerField(
        default=1,
        help_text=_('1 Dollar = 100 cents (1 dollar x Currency Factor(100) = 100)'),
        verbose_name=_('Currency Factor')
    )
    charges=models.DecimalField(
        default=0,
        decimal_places=3,
        max_digits=10,
        help_text=_('A fee added to the order total when the shopper pays with this method, in the method\'s '
                    'currency (for example 2.50, not 250 cents). It is not refundable.'),
        verbose_name=_('Payment method charges'),

    )
    is_active = models.BooleanField(default=False)

    class Meta:
        permissions = [('view_payments_dashboard', 'Can view the payments dashboard')]

    def __str__(self):
        return self.title

class PaypalTransaction(models.Model):
    reference = models.CharField(max_length=255)
    status = models.CharField(max_length=255)
    number = models.CharField(
        _("Order number"), max_length=128, db_index=True, unique=True)
