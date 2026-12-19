"""Platform admin for tiers and subscriptions. Public schema only; deny by default.

Every change that affects a store's entitlements goes through apps.subscriptions.services, so it is
validated, written to the append-only event history and audited after commit.
"""
from django.contrib import admin, messages
from django.core.exceptions import PermissionDenied, ValidationError
from django.db import connection
from django.shortcuts import get_object_or_404, redirect
from django.template.response import TemplateResponse
from django.urls import path, reverse
from django.utils.html import format_html, format_html_join
from django_tenants.utils import get_public_schema_name

from apps.subscriptions import services, status
from apps.subscriptions.admin_forms import (VALUE_FIELDS, ExtendGraceForm, OverrideForm, ReasonForm,
                                            SubscriptionForm, TierEntitlementForm, TierForm)
from apps.subscriptions.hosts import platform_host_allowed
from apps.subscriptions.models import (Entitlement, SubscriptionEvent, SubscriptionSettings,
                                       TenantEntitlementOverride, TenantSubscription, Tier, TierEntitlement)

PERMISSION = 'subscriptions.manage_subscriptions'

CACHE_DELAY_NOTE = ('Changes can take up to 5 minutes to reach every web server, because each server caches '
                    'store entitlements for that long.')


def on_public_schema():
    return connection.schema_name == get_public_schema_name()


def can_manage(request):
    user = getattr(request, 'user', None)
    return bool(on_public_schema() and platform_host_allowed(request) and user is not None
                and user.is_authenticated and user.is_active
                and user.is_staff and (user.is_superuser or user.has_perm(PERMISSION)))


class PublicSchemaOnlyMixin:
    """Deny by default: only on the public schema and a platform admin host, only for active staff who are
    superusers or hold the permission."""

    def has_module_permission(self, request):
        return can_manage(request)

    def has_view_permission(self, request, obj=None):
        return can_manage(request)

    def has_add_permission(self, request, *args):
        return can_manage(request)

    def has_change_permission(self, request, obj=None):
        return can_manage(request)

    def has_delete_permission(self, request, obj=None):
        return can_manage(request)


@admin.register(Entitlement)
class EntitlementAdmin(PublicSchemaOnlyMixin, admin.ModelAdmin):
    list_display = ('key', 'kind', 'label', 'group', 'display_order', 'is_active')
    list_filter = ('kind', 'group', 'is_active')
    readonly_fields = ('key', 'kind', 'group', 'is_active')
    fields = ('key', 'kind', 'group', 'is_active', 'label', 'description', 'display_order')

    def has_add_permission(self, request, *args):
        return False

    def has_delete_permission(self, request, obj=None):
        return False


class TierEntitlementInline(admin.TabularInline):
    model = TierEntitlement
    form = TierEntitlementForm
    fields = ('entitlement',) + VALUE_FIELDS
    readonly_fields = ('entitlement',)
    extra = 0
    can_delete = False

    def has_add_permission(self, request, obj=None):
        return False  # rows are created for every key automatically

    def has_view_permission(self, request, obj=None):
        return can_manage(request)

    def has_change_permission(self, request, obj=None):
        return can_manage(request)

    def has_delete_permission(self, request, obj=None):
        return False

    def get_queryset(self, request):
        return super().get_queryset(request).filter(entitlement__is_active=True).select_related('entitlement')


def _values(source):
    return {name: source.get(name) for name in VALUE_FIELDS}


@admin.register(Tier)
class TierAdmin(PublicSchemaOnlyMixin, admin.ModelAdmin):
    form = TierForm
    list_display = ('name', 'slug', 'is_public', 'is_fallback', 'is_trial', 'grace_days', 'display_order')
    prepopulated_fields = {'slug': ('name',)}
    inlines = [TierEntitlementInline]
    fieldsets = [
        (None, {'fields': ('name', 'slug', 'description', 'is_public', 'is_fallback', 'is_trial', 'grace_days',
                           'display_order', 'note'),
                'description': CACHE_DELAY_NOTE + ' Saving writes an event for every store on this tier. '
                                                  'Ticking "fallback" here moves the fallback role from the '
                                                  'current fallback tier, which is unticked automatically; '
                                                  'stores with no or an expired subscription then use this tier.'}),
    ]

    def save_model(self, request, obj, form, change):
        # Never save is_fallback directly: one_fallback_tier would be violated. Save without it, then let the
        # service untick the old fallback and tick this one (same atomic changeform_view transaction).
        wants_fallback = obj.is_fallback
        if wants_fallback and not (change and Tier.objects.filter(pk=obj.pk, is_fallback=True).exists()):
            obj.is_fallback = False
        super().save_model(request, obj, form, change)
        if wants_fallback and not Tier.objects.filter(pk=obj.pk, is_fallback=True).exists():
            services.make_fallback(obj, request.user, form.cleaned_data['note'])

    def has_delete_permission(self, request, obj=None):
        if obj is not None and (obj.is_fallback or obj.subscriptions.exists()):
            return False
        return can_manage(request)

    def delete_model(self, request, obj):
        if not self.has_delete_permission(request, obj):
            raise PermissionDenied
        super().delete_model(request, obj)

    def delete_queryset(self, request, queryset):
        # The bulk action checks permission without an object; never let it remove the fallback or a used tier.
        if any(not self.has_delete_permission(request, obj) for obj in queryset):
            raise PermissionDenied
        super().delete_queryset(request, queryset)

    def save_related(self, request, form, formsets, change):
        # Collect what changed before saving: a saved inline form's instance already holds the new values.
        changes = {}
        for formset in formsets:
            for inline_form in formset.initial_forms:
                if not inline_form.has_changed():
                    continue
                old, new = _values(inline_form.initial), _values(inline_form.cleaned_data)
                if old != new:
                    changes[inline_form.instance.entitlement.key] = {'old': old, 'new': new}
        fields = {name: {'old': form.initial.get(name), 'new': form.cleaned_data.get(name)}
                  for name in form.changed_data if name != 'note'}
        super().save_related(request, form, formsets, change)
        if changes or fields or not change:
            # Same transaction as the save (changeform_view is atomic): no event without the change.
            services.record_tier_edit(form.instance, request.user, form.cleaned_data['note'], changes, fields)


@admin.register(TenantSubscription)
class TenantSubscriptionAdmin(PublicSchemaOnlyMixin, admin.ModelAdmin):
    form = SubscriptionForm
    list_display = ('tenant', 'tier', 'status_label', 'current_period_end', 'grace_until', 'billing_cycle',
                    'action_links')
    list_filter = ('tier', 'billing_cycle')
    search_fields = ('tenant__name', 'tenant__schema_name')
    readonly_fields = ('grace_until', 'suspended_at', 'suspended_reason')
    fieldsets = [
        (None, {'fields': ('tenant', 'tier', 'current_period_end', 'billing_cycle', 'note'),
                'description': CACHE_DELAY_NOTE + ' Use the Extend grace, Suspend and Unsuspend actions '
                                                  'in the list for those changes.'}),
        ('State', {'fields': ('grace_until', 'suspended_at', 'suspended_reason')}),
    ]

    def has_delete_permission(self, request, obj=None):
        return False

    def get_readonly_fields(self, request, obj=None):
        fields = tuple(super().get_readonly_fields(request, obj))
        # A subscription never moves to another store.
        return fields + ('tenant',) if obj is not None else fields

    @admin.display(description='Status')
    def status_label(self, obj):
        return status.status_of(obj)

    @admin.display(description='Actions')
    def action_links(self, obj):
        name = 'admin:subscriptions_tenantsubscription_{}'
        links = [('Extend grace', name.format('extend_grace')),
                 ('Unsuspend', name.format('unsuspend')) if obj.suspended_at else ('Suspend', name.format('suspend'))]
        return format_html_join(' | ', '<a href="{}">{}</a>',
                                ((reverse(url, args=[obj.pk]), label) for label, url in links))

    def save_model(self, request, obj, form, change):
        # Never save directly: go through the service so an event and audit line are written.
        data = form.cleaned_data
        tenant = obj.tenant if change else data['tenant']
        saved = services.assign_tier(tenant, data['tier'], data['current_period_end'], data['billing_cycle'],
                                     request.user, data['note'])
        obj.pk = saved.pk

    def get_urls(self):
        info = 'subscriptions_tenantsubscription_{}'
        return [
            path('<int:object_id>/extend-grace/', self.admin_site.admin_view(self.extend_grace_view),
                 name=info.format('extend_grace')),
            path('<int:object_id>/suspend/', self.admin_site.admin_view(self.suspend_view),
                 name=info.format('suspend')),
            path('<int:object_id>/unsuspend/', self.admin_site.admin_view(self.unsuspend_view),
                 name=info.format('unsuspend')),
        ] + super().get_urls()

    def _action(self, request, object_id, form_class, title, run):
        if not can_manage(request):
            raise PermissionDenied
        subscription = get_object_or_404(TenantSubscription.objects.select_related('tenant', 'tier'), pk=object_id)
        # Only a POST (CSRF-checked by admin_view) changes anything; a GET just shows the form.
        form = form_class(request.POST if request.method == 'POST' else None)
        if request.method == 'POST' and form.is_valid():
            try:
                run(subscription, form.cleaned_data)
            except ValidationError as error:
                errors = error.message_dict if hasattr(error, 'error_dict') else {None: error.messages}
                for field, field_errors in errors.items():
                    form.add_error(field if field in form.fields else None, field_errors)
            else:
                self.message_user(request, '{}: done.'.format(title), messages.SUCCESS)
                return redirect('admin:subscriptions_tenantsubscription_changelist')
        context = dict(self.admin_site.each_context(request), title='{}: {}'.format(title, subscription.tenant.name),
                       form=form, subscription=subscription, opts=self.model._meta)
        return TemplateResponse(request, 'subscriptions/admin_action.html', context)

    def extend_grace_view(self, request, object_id):
        return self._action(request, object_id, ExtendGraceForm, 'Extend grace',
                            lambda sub, data: services.extend_grace(sub, data['until'], request.user, data['note']))

    def suspend_view(self, request, object_id):
        return self._action(request, object_id, ReasonForm, 'Suspend',
                            lambda sub, data: services.suspend(sub, request.user, data['note']))

    def unsuspend_view(self, request, object_id):
        return self._action(request, object_id, ReasonForm, 'Unsuspend',
                            lambda sub, data: services.unsuspend(sub, request.user, data['note']))


@admin.register(TenantEntitlementOverride)
class OverrideAdmin(PublicSchemaOnlyMixin, admin.ModelAdmin):
    form = OverrideForm
    list_display = ('tenant', 'entitlement', 'enabled', 'unlimited', 'limit', 'expires_at', 'created_by_label')
    list_filter = ('entitlement',)
    fieldsets = [
        (None, {'fields': ('tenant', 'entitlement', 'enabled', 'unlimited', 'limit', 'expires_at', 'note'),
                'description': CACHE_DELAY_NOTE}),
    ]

    def get_readonly_fields(self, request, obj=None):
        fields = tuple(super().get_readonly_fields(request, obj))
        return fields + ('tenant', 'entitlement') if obj is not None else fields

    def save_model(self, request, obj, form, change):
        data = form.cleaned_data
        saved = services.set_override(obj.tenant, obj.entitlement, request.user, data['note'],
                                      enabled=data['enabled'], limit=data['limit'], unlimited=data['unlimited'],
                                      expires_at=data['expires_at'])
        obj.pk = saved.pk

    def delete_model(self, request, obj):
        services.remove_override(obj, request.user, 'Removed in platform admin')

    def delete_queryset(self, request, queryset):
        for obj in queryset:
            self.delete_model(request, obj)


@admin.register(SubscriptionEvent)
class SubscriptionEventAdmin(PublicSchemaOnlyMixin, admin.ModelAdmin):
    """Append-only history: view only."""
    list_display = ('created_at', 'tenant_id', 'action', 'actor_label')
    list_filter = ('action',)

    def has_add_permission(self, request, *args):
        return False

    def has_change_permission(self, request, obj=None):
        return False

    def has_delete_permission(self, request, obj=None):
        return False


@admin.register(SubscriptionSettings)
class SubscriptionSettingsAdmin(PublicSchemaOnlyMixin, admin.ModelAdmin):
    def has_add_permission(self, request, *args):
        return can_manage(request) and not SubscriptionSettings.objects.exists()

    def has_delete_permission(self, request, obj=None):
        return False
