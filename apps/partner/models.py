from django.db import models
from django.utils.translation import gettext_lazy as _
from oscar.apps.partner.abstract_models import AbstractPartner, AbstractStockRecord

from apps.dashboard.settings.currency import store_currency

class Partner(AbstractPartner):
    image = models.ImageField(_('Image'), upload_to='partner_image', blank=True,
                              null=True, max_length=255)


class StockRecord(AbstractStockRecord):
    # New prices are in the store's currency (Oscar's default is the one platform-wide setting).
    price_currency = models.CharField(_('Currency'), max_length=12, default=store_currency)


from oscar.apps.partner.models import *  # noqa isort:skip