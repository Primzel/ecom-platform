import base64
import hashlib
import hmac
import logging

from django.conf import settings
from django.core.exceptions import ValidationError
from django.core.validators import URLValidator
from django.shortcuts import render
from django.utils.translation import gettext_lazy as _
from oscar.apps.order.models import Order
from oscar.apps.payment.exceptions import UnableToTakePayment

from apps.payment.models import SourceType

logger = logging.getLogger(__name__)

PRODUCTION_ENDPOINT = 'https://easypay.easypaisa.com.pk/easypay/Index.jsf'
UNAVAILABLE = _('This payment method is not available right now. Please choose another one.')


def endpoint_url():
    """Where the Easypay form posts (#72), or None when there is nowhere safe to post.

    EASYPAISA_ENDPOINT_URL (an https URL) wins. Without it, production falls back to the production endpoint;
    with DEBUG on there is no fallback, so development and sandbox stores never post real payment requests.
    """
    configured = (getattr(settings, 'EASYPAISA_ENDPOINT_URL', '') or '').strip()
    if configured:
        try:
            URLValidator(schemes=['https'])(configured)
        except ValidationError:
            logger.error('EASYPAISA_ENDPOINT_URL is not an https URL; Easypaisa payments are refused.')
            return None
        return configured
    if settings.DEBUG:
        return None
    return PRODUCTION_ENDPOINT


def is_production_endpoint():
    return endpoint_url() == PRODUCTION_ENDPOINT


def sign_value(value, signing_secret_key):
    signature = hmac.new(
        signing_secret_key.encode('utf-8'),
        value.encode('utf-8'),
        hashlib.sha256
    ).digest()
    return base64.b64encode(signature).decode('utf-8')


class Client():
    @classmethod
    def redirect(self, request, payment_method, basket, *args, **kwargs):
        form_action = endpoint_url()
        if form_action is None:  # handle_payment refuses first; this keeps redirect safe on its own.
            raise UnableToTakePayment(UNAVAILABLE)
        oscar_order = Order.objects.get(basket=basket)
        base_url = request.build_absolute_uri('/')[:-1]
        context = {
            'form_action': form_action,
            'form_data': {
                'orderRefNum': oscar_order.number,
                'storeId': payment_method.publishable_key,
                'amount': int(oscar_order.total_incl_tax),
                'postBackURL': f'{base_url}/checkout/thank-you/#',
                'autoRedirect': 1,
                'emailAddr': request.user.email if request.user.is_authenticated else '',
                'paymentMethod':'CC_PAYMENT_METHOD',
            }
        }
        context['form_data']['merchantHashedReq'] = sign_value(
            f"amount={context['form_data']['amount']}&emailAddr={context['form_data']['emailAddr']}&"
            f"orderRefNum={context['form_data']['orderRefNum']}&postBackURL={context['form_data']['postBackURL']}&"
            f"storeId={context['form_data']['storeId']}",
            payment_method.signing_secret_key
        )


        return render(request, 'oscar/checkout/partials/auto_post_form.html', context)

    @classmethod
    def handle_payment(cls, request, view, total, payment_method, *args, **kwargs):
        # Runs before the order is placed: refusing here keeps the basket and shows the shopper an error.
        if endpoint_url() is None:
            logger.warning('Easypaisa payment refused: no endpoint configured (set EASYPAISA_ENDPOINT_URL).')
            raise UnableToTakePayment(UNAVAILABLE)
        source_type, is_created = SourceType.objects.get_or_create(name=payment_method.title)
        return source_type, is_created
