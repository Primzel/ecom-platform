import importlib
import logging

from django.contrib import messages
from django.contrib.sites.shortcuts import get_current_site
from django.db import connection
from django.shortcuts import redirect
from django.urls import reverse, NoReverseMatch
from django.utils.translation import gettext_lazy as _
from django_tenants.utils import get_model
from oscar.apps.payment.exceptions import UnableToTakePayment
from oscar.core.loading import get_class

from apps.checkout.applicator import SurchargeApplicator
from apps.checkout.gateways import allowed_payment_methods, as_int

BillingAddress = get_model("order", "BillingAddress")
PaymentDetailsView = get_class("checkout.views", "PaymentDetailsView")
Source = get_model("payment", "Source")
SourceType = get_model("payment", "SourceType")

logger = logging.getLogger(__name__)
audit_logger = logging.getLogger('primzel.subscriptions')

# Gateways that capture funds in the browser before posting back: slug -> (POST fields, session keys) holding the capture.
CAPTURE_PAYLOAD_SOURCES = {
    'paypal': (('paypal_transaction_detail_object', 'paypal_object_str'), ('paypal_object_str',)),
}


def paypal_auto_submit(stripe_token, paypal_object_str):
    """Whether preview.html auto-submits the place-order form: a PayPal capture is present and no Stripe token (the
    template's own {% if stripe_token %}…{% elif paypal_object_str %} order)."""
    return not stripe_token and bool(paypal_object_str)


class PaymentDetailsView(PaymentDetailsView):

    def get_context_data(self, **kwargs):
        ctx = super(PaymentDetailsView, self).get_context_data(**kwargs)
        payment_method_object = self.get_allowed_payment_method(self.request, allow_captured=True)

        stripe_token = self.is_stripe_payment(self.request)
        paypal_object_str = self.is_paypal_payment(self.request)

        basket_surcharges = SurchargeApplicator(request=self.request).get_surcharges(basket=self.request.basket)

        ctx.update(dict(basket_surcharges=basket_surcharges))

        ctx.update(dict(
            payment_method=payment_method_object,
            stripe_token=stripe_token,
            paypal_object_str=paypal_object_str
        ))
        # Read by {% paypal_auto_submit %} (integrations_tags): view data a template can't rebind.
        self.request.checkout_paypal_auto_submit = paypal_auto_submit(stripe_token, paypal_object_str)

        return ctx

    def get_payment_method(self, request):
        return request.POST.get('payment_method') or request.session.get('selected_payment_method')

    def get_allowed_payment_method(self, request, allow_captured=False):
        """The single choke point resolving the selected payment method; fails closed.

        With allow_captured=True (placement and payment-handling steps only), a method whose gateway the tier no
        longer allows is still returned if the request carries that same gateway's already-captured payload, so a
        payment taken in the browser is never lost. The payload itself is validated by the gateway code.
        """
        pk = as_int(self.get_payment_method(request))
        method = allowed_payment_methods().filter(pk=pk).first()
        if method is not None or not allow_captured:
            return method
        from apps.payment.models import PaymentMethod
        method = PaymentMethod.objects.filter(pk=pk, is_active=True).select_related('payment_gateway').first()
        if method is None or not self._has_captured_payload(request, method.payment_gateway.slug):
            return None
        if not getattr(request, '_captured_gateway_logged', False):
            request._captured_gateway_logged = True
            basket = getattr(request, 'basket', None)
            audit_logger.warning('captured payment for disallowed gateway presented schema=%s basket_id=%s gateway=%s',
                                 connection.schema_name, getattr(basket, 'id', None), method.payment_gateway.slug)
        return method

    @staticmethod
    def _has_captured_payload(request, gateway_slug):
        fields, session_keys = CAPTURE_PAYLOAD_SOURCES.get(gateway_slug, ((), ()))
        return any(request.POST.get(f) for f in fields) or any(request.session.get(k) for k in session_keys)

    def set_selected_payment_method(self, request, payment_method):
        request.session['selected_payment_method'] = payment_method

    def set_paypal_object(self, request, paypal_object_str):
        request.session['paypal_object_str'] = paypal_object_str

    def set_stripe_token(self, request, stripe_token):
        request.session['stripe_token'] = stripe_token

    def handle_payment(self, order_number, total, **kwargs):
        payment_method = self.get_allowed_payment_method(self.request, allow_captured=True)
        if payment_method is None:
            raise UnableToTakePayment(_('This payment method is not available.'))

        # Resolved once here; the post-placement redirect reuses it rather than looking it up again.
        self._payment_method = payment_method

        module = importlib.import_module(
            'primzel.payment_gateways.gateway.{gateway}.client'.format(gateway=payment_method.payment_gateway.slug))
        Client = getattr(module, 'Client')

        source_type, is_created = Client.handle_payment(self.request, self, total, payment_method,
                                                        order_number=order_number)

        source = Source(
            source_type=source_type,
            currency=total.currency,
            amount_allocated=total.incl_tax,
            amount_debited=total.incl_tax
        )

        self.add_payment_source(source)

    def handle_payment_details_submission(self, request):
        if self.get_payment_method(request) and self.get_allowed_payment_method(request, allow_captured=True) is None:
            messages.error(request, _('Please choose an available payment method.'))
            return redirect('checkout:payment-details')
        self.clean_session(request)
        return self.render_preview(request)

    def is_stripe_payment(self, request):
        return request.POST.get('stripe_token', False) or request.session.get('stripe_token', False)

    def is_paypal_payment(self, request):
        return request.POST.get('paypal_transaction_detail_object', False) or request.session.get('paypal_object_str',
                                                                                                  False)

    def render_preview(self, request, **kwargs):
        stripe_token = self.is_stripe_payment(request)
        self.set_stripe_token(request, stripe_token)

        paypal_object_str = self.is_paypal_payment(request)
        self.set_paypal_object(request, paypal_object_str)

        allowed = self.get_allowed_payment_method(request, allow_captured=True)
        self.set_selected_payment_method(request, allowed.pk if allowed else None)

        return super(PaymentDetailsView, self).render_preview(request, **kwargs)

    def clean_session(self, request):
        try:
            del request.session['selected_payment_method']
        except KeyError:
            pass
        try:
            del request.session['stripe_token']
        except KeyError:
            pass
        try:
            del request.session['paypal_object_str']
        except KeyError:
            pass
    def handle_successful_order(self, order):
        self._placed_order = order
        return super().handle_successful_order(order)

    def send_order_placed_email(self, order):
        """The order is saved and paid for by now: a mail failure must not reach Oscar's catch-all, which would tell
        the customer the order failed and restore the basket. Logs the order number and error type only, since SMTP
        errors can carry recipient addresses."""
        try:
            super().send_order_placed_email(order)
        except Exception as error:
            logger.error('Order #%s: order confirmation email not sent (%s)', order.number, type(error).__name__)

    def handle_place_order_submission(self, request):
        response = super(PaymentDetailsView, self).handle_place_order_submission(request)
        payment_method = getattr(self, '_payment_method', None)
        if payment_method is None or getattr(self, '_placed_order', None) is None:
            # No order was placed (for example the gateway refused the payment): Oscar's response already
            # re-renders the preview with the error. A gateway redirect would look up an order that does not exist.
            return response

        self.clean_session(request)

        module = importlib.import_module(
            'primzel.payment_gateways.gateway.{gateway}.client'.format(gateway=payment_method.payment_gateway.slug))
        Client = getattr(module, 'Client')
        if hasattr(Client, 'redirect'):
            return Client.redirect(
                self.request,
                payment_method=payment_method,
                response=response,
                **self.build_submission()
            )
        return response

    def get_message_context(self, order, code=None):
        site = get_current_site(self.request)
        ctx = {
            'user': self.request.user,
            'order': order,
            'site': site,
            'lines': order.lines.all(),
            'request': self.request
        }

        # Attempt to add the order status URL to the email template ctx.
        try:
            if self.request.user.is_authenticated:
                path = reverse('customer:order',
                               kwargs={'order_number': order.number})
            else:
                path = reverse('customer:anon-order',
                               kwargs={'order_number': order.number,
                                       'hash': order.verification_hash()})
        except NoReverseMatch:
            # We don't care that much if we can't resolve the URL
            pass
        else:
            ctx['status_url'] = 'http://%s%s' % (site.domain, path)
        return ctx
