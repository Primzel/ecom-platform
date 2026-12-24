from decimal import ROUND_HALF_UP, Decimal as D

from oscar.apps.checkout import applicator

from apps.checkout.gateways import as_int
from apps.checkout.surcharges import FlatCharge


class SurchargeApplicator(applicator.SurchargeApplicator):
    def __init__(self, request=None, context=None):
        super().__init__(request=request, context=context)

    def get_payment_method(self):
        return self.request.POST.get('payment_method') or self.request.session.get('selected_payment_method')

    def get_surcharges(self, basket, **kwargs):
        from apps.checkout.gateways import allowed_payment_methods

        payment_method = allowed_payment_methods().filter(pk=as_int(self.get_payment_method())).first()
        if payment_method is None or payment_method.charges <= 0:
            return ()
        # ``charges`` is in major units, like the basket. The currency factor converts to a gateway's minor
        # units and is applied only at the gateway (#77).
        fee = D(payment_method.charges).quantize(D('0.01'), rounding=ROUND_HALF_UP)
        return (
            FlatCharge(name=payment_method.title, code=payment_method.payment_gateway.slug, excl_tax=fee, incl_tax=fee),
        )
