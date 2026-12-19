from oscar.apps.payment.admin import *  # noqa

from apps.payment.models import PaymentMethod


@admin.register(PaymentMethod)
class PaymentMethodAdmin(admin.ModelAdmin):
    """Read-only. Payment methods are configured in the store dashboard; secrets are never shown here."""
    list_display = ('title', 'payment_gateway', 'price_currency', 'is_active')
    exclude = ('secret_key', 'signing_secret_key')

    def has_add_permission(self, request):
        return False

    def has_change_permission(self, request, obj=None):
        return False

    def has_delete_permission(self, request, obj=None):
        return False
