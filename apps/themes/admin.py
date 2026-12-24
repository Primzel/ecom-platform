"""Platform admin for themes. Public schema and platform admin host only, superusers only (deny by default): a store's
own admin site must never list the registry, because allowances and pins span every store.

Every change goes through apps.themes.services, which checks permission again and writes the audit event.
"""
from django import forms
from django.contrib import admin, messages
from django.core.exceptions import PermissionDenied
from django.db import connection
from django.shortcuts import redirect
from django.template.response import TemplateResponse
from django.urls import path, reverse
from django_tenants.utils import get_public_schema_name

from apps.subscriptions.hosts import platform_host_allowed
from apps.themes import services
from apps.themes.errors import ThemeError
from apps.themes.manifest import NAME_RE, VERSION_RE
from apps.themes.models import TenantThemeAllowance, TenantThemePin, Theme, ThemeVersion


def can_manage(request):
    user = getattr(request, 'user', None)
    return bool(connection.schema_name == get_public_schema_name() and platform_host_allowed(request)
                and user is not None and user.is_authenticated and user.is_active and user.is_superuser)


class PlatformOnlyMixin:
    def has_module_permission(self, request):
        return can_manage(request)

    def has_view_permission(self, request, obj=None):
        return can_manage(request)

    def has_add_permission(self, request, *args):
        return False

    def has_change_permission(self, request, obj=None):
        return False

    def has_delete_permission(self, request, obj=None):
        return False


class InstallForm(forms.Form):
    name = forms.RegexField(regex=NAME_RE, max_length=50, help_text='The theme name in theme.json, e.g. eggs.')
    version = forms.RegexField(regex=VERSION_RE, max_length=50, help_text='An exact published version, e.g. 1.4.0.')


@admin.register(Theme)
class ThemeAdmin(PlatformOnlyMixin, admin.ModelAdmin):
    list_display = ('name', 'display_name', 'tier', 'created_at')
    readonly_fields = list_display


@admin.register(ThemeVersion)
class ThemeVersionAdmin(PlatformOnlyMixin, admin.ModelAdmin):
    list_display = ('theme', 'version', 'status', 'key_id', 'installed_at', 'approved_at')
    list_filter = ('status', 'theme')
    readonly_fields = ('theme', 'version', 'status', 'manifest', 'sha256', 'key_id', 'installed_by_id',
                       'installed_at', 'approved_at')
    actions = ('approve_versions', 'revoke_versions')
    change_list_template = 'themes/admin/themeversion_change_list.html'

    def get_urls(self):
        return [path('install/', self.admin_site.admin_view(self.install_view), name='themes_themeversion_install')] \
            + super().get_urls()

    def install_view(self, request):
        if not can_manage(request):
            raise PermissionDenied
        form = InstallForm(request.POST or None)
        if request.method == 'POST' and form.is_valid():
            try:
                version = services.install(form.cleaned_data['name'], form.cleaned_data['version'], user=request.user)
            except ThemeError as error:
                form.add_error(None, str(error))
            else:
                messages.success(request, f'Installed {version}. Approve it to let stores choose it.')
                return redirect(reverse('admin:themes_themeversion_changelist'))
        context = {**self.admin_site.each_context(request), 'title': 'Install a theme version', 'form': form,
                   'opts': self.model._meta}
        return TemplateResponse(request, 'themes/admin/install.html', context)

    def _run(self, request, queryset, fn, verb):
        for version in queryset.select_related('theme'):
            try:
                fn(version, user=request.user)
                self.message_user(request, f'{verb} {version}.')
            except ThemeError as error:
                self.message_user(request, f'{version}: {error}', messages.ERROR)

    @admin.action(description='Approve selected versions')
    def approve_versions(self, request, queryset):
        self._run(request, queryset, services.approve, 'Approved')

    @admin.action(description='Revoke selected versions')
    def revoke_versions(self, request, queryset):
        self._run(request, queryset, services.revoke, 'Revoked')

    def get_actions(self, request):
        return super().get_actions(request) if can_manage(request) else {}


class AllowanceForm(forms.ModelForm):
    class Meta:
        model = TenantThemeAllowance
        fields = ('tenant', 'theme')

    def clean(self):
        data = super().clean()
        tenant, theme = data.get('tenant'), data.get('theme')
        if tenant and theme and theme.tier == Theme.TIER_STORE and theme.owner_tenant_id != tenant.pk:
            raise forms.ValidationError('A store theme is available only to the store that owns it.')
        return data


@admin.register(TenantThemeAllowance)
class AllowanceAdmin(PlatformOnlyMixin, admin.ModelAdmin):
    list_display = ('tenant', 'theme', 'created_at')
    list_filter = ('theme',)
    form = AllowanceForm

    def has_add_permission(self, request, *args):
        return can_manage(request)

    def has_delete_permission(self, request, obj=None):
        return can_manage(request)

    def save_model(self, request, obj, form, change):
        try:
            services.allow(obj.tenant, obj.theme, user=request.user)
        except ThemeError as error:  # backstop; the form already refuses these
            self.message_user(request, str(error), messages.ERROR)

    def delete_model(self, request, obj):
        try:
            services.disallow(obj.tenant, obj.theme, user=request.user)
        except ThemeError as error:
            self.message_user(request, str(error), messages.ERROR)

    def delete_queryset(self, request, queryset):
        for obj in queryset.select_related('tenant', 'theme'):
            self.delete_model(request, obj)


@admin.register(TenantThemePin)
class PinAdmin(PlatformOnlyMixin, admin.ModelAdmin):
    list_display = ('tenant', 'version', 'previous_version', 'changed_at', 'changed_by_id')
    readonly_fields = list_display
