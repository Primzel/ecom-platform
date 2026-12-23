from django import template
from django.db import connection
from django.utils import timezone
from django_tenants.utils import get_public_schema_name

from apps.dashboard.announcements import services

register = template.Library()


@register.simple_tag
def get_announcement_bar():
    """The store's announcement bar as the theme shows it now, or None on the public schema."""
    if connection.schema_name == get_public_schema_name():
        return None
    return services.storefront_bar(timezone.now())
