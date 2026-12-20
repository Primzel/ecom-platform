from django.contrib import admin
from django.db import connection
from django_tenants.admin import TenantAdminMixin
from django_tenants.utils import get_public_schema_name

from multitenancy.models import Tenant


class PublicSchemaOnlyAdminMixin:
    """Platform-admin pages work only on the public schema; everywhere else they deny.

    /admin/ is served on every store domain and the public schema stays on the search path
    for store requests, so without this a store superuser could see and edit platform rows
    (such as every store's Tenant). Off the public schema every permission is refused, which
    also hides the model from the admin index. On the public schema Django's own permission
    checks still apply.
    """

    @staticmethod
    def _on_public_schema():
        return connection.schema_name == get_public_schema_name()

    def has_module_permission(self, request):
        return self._on_public_schema() and super().has_module_permission(request)

    def has_view_permission(self, request, obj=None):
        return self._on_public_schema() and super().has_view_permission(request, obj)

    def has_add_permission(self, request):
        return self._on_public_schema() and super().has_add_permission(request)

    def has_change_permission(self, request, obj=None):
        return self._on_public_schema() and super().has_change_permission(request, obj)

    def has_delete_permission(self, request, obj=None):
        return self._on_public_schema() and super().has_delete_permission(request, obj)


@admin.register(Tenant)
class ClientAdmin(PublicSchemaOnlyAdminMixin, TenantAdminMixin, admin.ModelAdmin):
    list_display = ('name', 'paid_until')
