"""The store's currency: which codes a store may choose, their minor units, and the current store's code.

Codes and minor units come from Babel's CLDR data, which Oscar already depends on. Only currencies that are legal
tender in some territory today can be chosen, so historic codes (DEM, FRF, ...) are refused.
"""
from functools import lru_cache

from babel.core import get_global
from babel.numbers import get_currency_precision, get_territory_currencies
from django.core.exceptions import ValidationError
from django.db import connection
from django_tenants.utils import get_public_schema_name
from django.utils.translation import gettext_lazy as _
from oscar.core.utils import get_default_currency


@lru_cache(maxsize=1)
def available_currencies():
    """Sorted ISO 4217 codes that are legal tender somewhere today."""
    codes = set()
    for territory in get_global('territory_currencies'):
        codes.update(get_territory_currencies(territory, tender=True, non_tender=False))
    return tuple(sorted(codes))


def is_available(code):
    return isinstance(code, str) and code in available_currencies()


def validate_currency(value):
    if not is_available(value):
        raise ValidationError(_('Choose a currency from the list.'), code='invalid_currency')


def currency_factor(code):
    """Minor units per major unit: USD 100, JPY 1, KWD 1000. Gateways charge in minor units."""
    return 10 ** get_currency_precision(code)


def store_currency():
    """The current store's currency: its saved setting, or the platform default before it has saved settings.
    Reads the current tenant schema only. Model field defaults call this, so outside a store (the public schema has
    no settings table) it returns the platform default instead of querying."""
    from apps.dashboard.settings.models import Setting  # the model imports validate_currency from here

    if getattr(connection, 'schema_name', None) in (None, get_public_schema_name()):
        return get_default_currency()
    setting = Setting.current()
    if setting is not None and setting.currency:
        return setting.currency
    return get_default_currency()
