from django.db import connection
from django_tenants.utils import get_public_schema_name

from apps.dashboard.settings.models import Setting
from apps.payment.models import PaymentMethod


def store(request):
    # The public schema (platform admin) has no store settings or payment methods.
    if connection.schema_name == get_public_schema_name():
        return {}
    return {
        'setting': Setting.current(),
        'payment_methods': PaymentMethod.objects.filter(is_active=True),
    }
