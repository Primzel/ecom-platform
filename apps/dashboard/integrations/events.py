"""Standard e-commerce events for catalog integrations.

Only product and order facts: never the shopper's name, email, address, phone, customer id or IP.
The basket id is kept in the server-side session only (to fire begin_checkout once per basket); it is never rendered.
"""
import logging
from decimal import Decimal, InvalidOperation

from django.db import connection
from django.utils.crypto import salted_hmac

from apps.dashboard.integrations import zones

logger = logging.getLogger('primzel.integrations')

ALLOWED_EVENT_KEYS = frozenset({'event', 'ecommerce'})
ALLOWED_ECOMMERCE_KEYS = frozenset({'currency', 'value', 'items', 'transaction_id', 'tax', 'shipping'})
ALLOWED_ITEM_KEYS = frozenset({'item_id', 'item_name', 'item_category', 'price', 'quantity'})

SESSION_QUEUE = 'integrations_events'
SESSION_PURCHASES = 'integrations_purchases'
SESSION_CHECKOUT = 'integrations_checkout_basket'
MAX_QUEUE, MAX_PURCHASES = 10, 20


def _money(value):
    try:
        return str(Decimal(value).quantize(Decimal('0.01')))
    except (TypeError, InvalidOperation):
        return '0.00'


def _quantity(value):
    try:
        return min(max(int(value), 1), 999)
    except (TypeError, ValueError):
        return 1


def _category(product):
    category = product.get_categories().first()
    return category.name if category else ''


def _product_item(product, price, quantity=1):
    return {'item_id': product.upc or str(product.pk), 'item_name': product.get_title(),
            'item_category': _category(product), 'price': _money(price), 'quantity': _quantity(quantity)}


def _price(request, product):
    price = request.strategy.fetch_for_product(product).price
    if not price.exists:
        return None, None
    return (price.incl_tax if price.is_tax_known else price.excl_tax), price.currency


def _event(name, currency, value, items, **extra):
    ecommerce = {'currency': currency, 'value': _money(value), 'items': items}
    ecommerce.update(extra)
    return {'event': name, 'ecommerce': ecommerce}


def view_item(request, product):
    price, currency = _price(request, product)
    if currency is None:
        return None
    return _event('view_item', currency, price, [_product_item(product, price)])


def queue_add_to_cart(request, product):
    price, currency = _price(request, product)
    if currency is None:
        return
    quantity = _quantity(getattr(request, 'POST', {}).get('quantity', 1))
    event = _event('add_to_cart', currency, Decimal(price) * quantity, [_product_item(product, price, quantity)])
    queue = list(request.session.get(SESSION_QUEUE, []))[-(MAX_QUEUE - 1):]
    request.session[SESSION_QUEUE] = queue + [event]


def begin_checkout(request):
    basket = getattr(request, 'basket', None)
    if basket is None or basket.is_empty or request.session.get(SESSION_CHECKOUT) == basket.id:
        return None
    request.session[SESSION_CHECKOUT] = basket.id
    items = [_product_item(line.product,
                           line.unit_price_incl_tax if line.is_tax_known else line.unit_price_excl_tax,
                           line.quantity)
             for line in basket.all_lines()]
    value = basket.total_incl_tax if basket.is_tax_known else basket.total_excl_tax
    return _event('begin_checkout', basket.currency, value, items)


def _transaction_id(order):
    """Opaque per-store id: stable for the same order (so GA4 dedupe works), never exposes the order number.

    HMAC-SHA256 keyed with SECRET_KEY: rotating SECRET_KEY changes every id, so a provider will not match orders
    placed before the rotation to those after it.
    """
    return salted_hmac('integrations-transaction-id', f'{connection.schema_name}:{order.number}',
                       algorithm='sha256').hexdigest()[:20]


def purchase(request, order):
    # Only the session that placed the order may report it (Oscar sets checkout_order_id when it is placed);
    # a superuser or fallback lookup on the thank-you page must not leak another shopper's order.
    if request.session.get('checkout_order_id') != order.pk:
        return None
    done = list(request.session.get(SESSION_PURCHASES, []))
    if order.number in done:
        return None
    items = [{'item_id': line.upc or (str(line.product_id) if line.product_id else ''), 'item_name': line.title,
              'item_category': '', 'price': _money(line.unit_price_incl_tax), 'quantity': _quantity(line.quantity)}
             for line in order.lines.all()]
    event = _event('purchase', order.currency, order.total_incl_tax, items, transaction_id=_transaction_id(order),
                   tax=_money(order.total_incl_tax - order.total_excl_tax), shipping=_money(order.shipping_incl_tax))
    # Marked only once the event is built: a failure above leaves the order to be reported on the next load.
    request.session[SESSION_PURCHASES] = (done + [order.number])[-MAX_PURCHASES:]
    return event


def _safe(builder, *args):
    try:
        return builder(*args)
    except Exception as exc:  # analytics must never break a page
        logger.warning('integrations_events_failed schema=%s error=%s', connection.schema_name, type(exc).__name__)
        return None


def page_events(request, context, zone):
    if zone not in (zones.GENERAL, zones.CHECKOUT):
        return []  # leave queued events for the next page where tags run
    found = list(request.session.pop(SESSION_QUEUE, []))
    match = getattr(request, 'resolver_match', None)
    name = match.view_name if match else None
    if name == 'catalogue:detail' and context.get('product') is not None:
        found.append(_safe(view_item, request, context['product']))
    elif name == 'checkout:shipping-address':
        found.append(_safe(begin_checkout, request))
    elif name == 'checkout:thank-you' and context.get('order') is not None:
        found.append(_safe(purchase, request, context['order']))
    return [event for event in found if event]
