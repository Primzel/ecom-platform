"""Conversion between major units (prices, baskets, orders) and Stripe's minor units (cents)."""
from decimal import ROUND_HALF_UP, Decimal


def to_minor_units(amount, factor):
    """``amount`` in major units times the currency factor, rounded half up to a whole minor unit."""
    return int((Decimal(str(amount)) * factor).quantize(Decimal('1'), rounding=ROUND_HALF_UP))


def to_major_units(amount, factor):
    """A Stripe minor-unit ``amount`` back in major units, as a Decimal."""
    return Decimal(amount) / Decimal(factor)
