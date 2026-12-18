from django.db import connection

from apps.subscriptions.resolver import get_entitlements

PREFIX = 'payments.gateway.'


def enabled_gateway_slugs(tenant):
    """Gateway slugs the tenant's plan includes. Only registry keys are ever present, so unregistered gateways fail closed."""
    entitlements = get_entitlements(tenant)
    return {key[len(PREFIX):] for key, value in entitlements.values.items() if key.startswith(PREFIX) and value}


def allowed_payment_methods():
    """Active payment methods whose gateway the store's tier allows. Unregistered gateways are never allowed."""
    from apps.payment.models import PaymentMethod
    return PaymentMethod.objects.filter(is_active=True,
                                        payment_gateway__slug__in=enabled_gateway_slugs(connection.tenant))
