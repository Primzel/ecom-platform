from django.db import connection

from apps.subscriptions.resolver import get_entitlements

PREFIX = 'payments.gateway.'


def as_int(value):
    try:
        return int(value)
    except (TypeError, ValueError):
        return None


def enabled_gateway_slugs(tenant):
    """Gateway slugs the tenant's plan includes. Only registered feature keys count, so unregistered gateways fail closed."""
    entitlements = get_entitlements(tenant)
    return {key[len(PREFIX):] for key in entitlements.values
            if key.startswith(PREFIX) and entitlements.has_feature(key)}


def allowed_payment_methods():
    """Active payment methods whose gateway the store's tier allows. Unregistered gateways are never allowed."""
    from apps.payment.models import PaymentMethod
    # Secrets are deferred: listing methods never decrypts them. They load (and decrypt) only on access.
    return (PaymentMethod.objects.filter(is_active=True,
                                         payment_gateway__slug__in=enabled_gateway_slugs(connection.tenant))
            .defer('secret_key', 'signing_secret_key'))
