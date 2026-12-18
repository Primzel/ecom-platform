from django.contrib import admin

from apps.dashboard.settings.models import Setting


@admin.register(Setting)
class SettingAdmin(admin.ModelAdmin):
    """Kept for support. Staff use Dashboard → Settings → Store settings. One settings record per store, so no
    adding once a row exists and no deleting."""
    list_display = ('store_name', 'is_active', 'updated_at')

    def has_add_permission(self, request):
        return not Setting.objects.exists() and super().has_add_permission(request)

    def has_delete_permission(self, request, obj=None):
        return False
