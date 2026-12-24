from django.db import connection
from django_tenants.utils import get_public_schema_name

from apps.checkout.gateways import allowed_payment_methods
from apps.dashboard.settings.footer_services import storefront_footer
from apps.dashboard.settings.models import Setting


def store(request):
    # The public schema (platform admin) has no store settings or payment methods.
    if connection.schema_name == get_public_schema_name():
        return {}
    return {
        'setting': Setting.current(),
        'payment_methods': allowed_payment_methods(),
        'footer': storefront_footer(),
    }
