import logging

from django.db import connection
from django.dispatch import receiver
from oscar.apps.basket.signals import basket_addition

from apps.dashboard.integrations import events, services, zones

logger = logging.getLogger('primzel.integrations')


@receiver(basket_addition, dispatch_uid='integrations_add_to_cart')
def queue_add_to_cart(sender, product, user, request, **kwargs):
    """Queue an add_to_cart event for the next page view, only when this store runs catalog integrations."""
    try:
        tenant = getattr(request, 'tenant', None) or getattr(connection, 'tenant', None)
        if services.active_tags(tenant, zones.GENERAL).integrations:
            events.queue_add_to_cart(request, product)
    except Exception as exc:  # analytics must never break adding to the basket
        logger.warning('add_to_cart_event_failed schema=%s error=%s', connection.schema_name, type(exc).__name__)
