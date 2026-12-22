from django.db.models import Q
from oscar.apps.shipping import repository
from oscar.core.loading import get_model

OrderAndItemCharges = get_model('shipping', 'OrderAndItemCharges')


class Repository(repository.Repository):
    @property
    def methods(self):
        return OrderAndItemCharges.objects.all()

    def get_available_shipping_methods(self, basket, shipping_addr=None, **kwargs):
        """Methods for the shipping address's country: those with no countries set, or with that country (#68).

        With no address yet (the basket page's estimate) every method is offered. Oscar's checkout session
        validates the chosen method code against this same list, so a method for another country is refused
        at order placement too, not only hidden.
        """
        methods = self.methods
        country_id = getattr(shipping_addr, 'country_id', None)
        if country_id:
            methods = methods.filter(Q(countries__isnull=True) | Q(countries=country_id)).distinct()
        return list(methods)
