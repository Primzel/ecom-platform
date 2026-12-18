from decimal import Decimal as D

from oscar.apps.checkout import applicator

from apps.checkout.surcharges import FlatCharge


def _as_int(value):
    try:
        return int(value)
    except (TypeError, ValueError):
        return None


class SurchargeApplicator(applicator.SurchargeApplicator):
    def __init__(self, request=None, context=None):
        super().__init__(request=request, context=context)

    def get_payment_method(self):
        return self.request.POST.get('payment_method') or self.request.session.get('selected_payment_method')

    def get_surcharges(self, basket, **kwargs):
        from apps.checkout.gateways import allowed_payment_methods

        payment_method = allowed_payment_methods().filter(pk=_as_int(self.get_payment_method())).first()
        if payment_method is None or payment_method.charges <= 0:
            return ()
        return (
            FlatCharge(
                name=payment_method.title,
                code=payment_method.payment_gateway.slug,
                excl_tax=D(payment_method.charges * payment_method.currency_factory),
                incl_tax=D(payment_method.charges * payment_method.currency_factory)
            ),
        )
