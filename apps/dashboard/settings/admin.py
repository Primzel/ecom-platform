from django.contrib import admin

from apps.dashboard.settings.models import Setting


@admin.register(Setting)
class SettingAdmin(admin.ModelAdmin):
    """Read-only, kept so support can look at a store's settings. Staff change them in Dashboard → Settings →
    Store settings, which validates every field, detects concurrent edits and writes the audit line; edits here
    would skip all three."""
    list_display = ('store_name', 'is_active', 'updated_at')

    def has_add_permission(self, request):
        return False

    def has_change_permission(self, request, obj=None):
        return False

    def has_delete_permission(self, request, obj=None):
        return False
