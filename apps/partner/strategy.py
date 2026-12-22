"""
Pricing strategy for the store. It forks Oscar's ``partner.strategy`` module,
which ``get_class('partner.strategy', ...)`` loads.

Oscar prices a parent product with its *first* child stockrecord, even when
that child is out of stock or isn't the cheapest. Storefront cards then showed
a price customers couldn't buy at. Here a parent is priced at its cheapest
child that can be bought. When no child can be bought, its price is unavailable.
"""
from oscar.apps.partner.strategy import *  # noqa: F401,F403
from oscar.apps.partner.strategy import Default as CoreDefault
from oscar.apps.partner.strategy import Selector as CoreSelector


class CheapestAvailableChildPricing:
    """
    Strategy mixin: give the tax mixin's ``parent_pricing_policy`` only the
    children that can be bought, cheapest first. Its own rule ("price from the
    first stockrecord") then returns the lowest buyable price, with tax handled
    as before.
    """

    def available_children_stock(self, children_stock):
        available = [
            (child, stockrecord) for child, stockrecord in children_stock
            if stockrecord is not None and stockrecord.price is not None
            and self.availability_policy(child, stockrecord).is_available_to_buy
        ]
        return sorted(available, key=lambda pair: pair[1].price)

    def parent_pricing_policy(self, product, children_stock):
        return super().parent_pricing_policy(product, self.available_children_stock(children_stock))


class Default(CheapestAvailableChildPricing, CoreDefault):
    pass


class Selector(CoreSelector):
    def strategy(self, request=None, user=None, **kwargs):
        return Default(request)
