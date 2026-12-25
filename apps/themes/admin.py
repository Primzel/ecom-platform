"""Platform admin for themes. Public schema and platform admin host only, superusers only (deny by default): a store's
own admin site must never list the registry, because allowances and pins span every store.

The store theme review (StoreThemeReview) is the one exception to "superusers only": active staff holding
themes.review_store_theme may use it too, still only on the public schema and a platform admin host. It is
cross-tenant by design, so it shows the owning store's schema name only (no domain, store name or e-mail address).

Every change goes through apps.themes.services / store_services, which check permission again and write the audit
event.
"""
from django import forms
from django.contrib import admin, messages
from django.core.exceptions import ImproperlyConfigured, PermissionDenied
from django.db import connection
from django.http import Http404, HttpResponseNotAllowed, HttpResponseRedirect
from django.shortcuts import redirect
from django.template.response import TemplateResponse
from django.urls import path, reverse
from django_tenants.utils import get_public_schema_name

from apps.subscriptions.hosts import platform_host_allowed
from apps.themes import services, store_services
from apps.themes.audit import audit
from apps.themes.errors import ThemeError
from apps.themes.manifest import NAME_RE, VERSION_RE
from apps.themes.models import StoreThemeReview, TenantThemeAllowance, TenantThemePin, Theme, ThemeVersion


def on_platform(request):
    """The public schema, on a platform admin host. Every platform admin page needs this first."""
    return bool(connection.schema_name == get_public_schema_name() and platform_host_allowed(request))


def can_manage(request):
    user = getattr(request, 'user', None)
    return bool(on_platform(request)
                and user is not None and user.is_authenticated and user.is_active and user.is_superuser)


def can_review(request):
    """The admin-side twin of store_services._require_platform_reviewer, plus the platform host: an active superuser,
    or active staff holding themes.review_store_theme."""
    user = getattr(request, 'user', None)
    return bool(on_platform(request) and user is not None and user.is_authenticated and user.is_active
                and (user.is_superuser or (user.is_staff and user.has_perm(store_services.REVIEW_PERM))))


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
        # Store versions are approved only through the store theme review (which needs a submitted version).
        skipped = queryset.filter(theme__tier=Theme.TIER_STORE).count()
        if skipped:
            self.message_user(request, f'Skipped {skipped} store-uploaded version(s): approve those in Store theme '
                                       'reviews.', messages.WARNING)
        self._run(request, queryset.exclude(theme__tier=Theme.TIER_STORE), services.approve, 'Approved')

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


# --- store theme review ----------------------------------------------------------------------------------------

REVIEW_STATUSES = (ThemeVersion.STATUS_SUBMITTED, ThemeVersion.STATUS_APPROVED, ThemeVersion.STATUS_REJECTED,
                   ThemeVersion.STATUS_ARCHIVED)


class ReviewStatusFilter(admin.SimpleListFilter):
    """Submitted (the queue, the default), approved, rejected or archived. There is no "all"; an unknown value
    falls back to the queue."""
    title = 'status'
    parameter_name = 'review_status'

    def lookups(self, request, model_admin):
        return [(status, label) for status, label in ThemeVersion.STATUSES if status in REVIEW_STATUSES]

    def _status(self):
        value = self.value()
        return value if value in REVIEW_STATUSES else ThemeVersion.STATUS_SUBMITTED

    def choices(self, changelist):
        current = self._status()
        for status, label in self.lookup_choices:
            yield {'selected': current == status, 'display': label,
                   'query_string': changelist.get_query_string({self.parameter_name: status})}

    def queryset(self, request, queryset):
        return queryset.filter(status=self._status())


def review_status(request):
    value = request.GET.get(ReviewStatusFilter.parameter_name)
    return value if value in REVIEW_STATUSES else ThemeVersion.STATUS_SUBMITTED


class RejectForm(forms.Form):
    note = forms.CharField(widget=forms.Textarea(attrs={'rows': 4}), max_length=store_services.MAX_NOTE_CHARS,
                           strip=True, help_text='Shown to the store. Required.')


class TakedownForm(forms.Form):
    reason = forms.CharField(widget=forms.Textarea(attrs={'rows': 3}), max_length=5000, strip=True,
                             help_text='Incident response (IR-4): moves every store off this version to its previous '
                                       'platform theme (or the platform templates), revokes it and removes its '
                                       'published files, now. Kept as the version\'s review note. Required.')


def _items(value):
    return value if isinstance(value, list) else []


def _text(value):
    return value if isinstance(value, str) else ('' if value is None else str(value))


def report_context(report):
    """The review report as plain lists of strings for the template. Every string is store-supplied and hostile:
    the template autoescapes it and never marks it safe. A malformed report renders as empty sections."""
    report = report if isinstance(report, dict) else {}
    lint = [{key: _text(item.get(key)) for key in ('path', 'line', 'rule', 'message')}
            for item in _items(report.get('lint')) if isinstance(item, dict)]
    binaries = [{key: _text(item.get(key)) for key in ('path', 'sha256', 'size', 'status')}
                for item in _items(report.get('binaries')) if isinstance(item, dict)]
    diffs = report.get('diffs') if isinstance(report.get('diffs'), dict) else {}
    scan = report.get('scan') if isinstance(report.get('scan'), dict) else {}
    return {
        'present': bool(report),
        'added': [_text(p) for p in _items(report.get('added'))],
        'changed': [_text(p) for p in _items(report.get('changed'))],
        'removed': [_text(p) for p in _items(report.get('removed'))],
        'unchanged_count': _text(report.get('unchanged_count')),
        'previous_version': _text(report.get('previous_version')),
        'binaries': binaries,
        'diffs': [(_text(path), [_text(line) for line in _items(lines)]) for path, lines in sorted(
            diffs.items(), key=lambda item: _text(item[0]))],
        'truncated': report.get('truncated') is True,
        'lint': lint,
        'scan': {'known': 'clean' in scan, 'clean': scan.get('clean') is True,
                 'signature': _text(scan.get('signature'))},
    }


@admin.register(StoreThemeReview)
class StoreThemeReviewAdmin(admin.ModelAdmin):
    """Approve or reject submitted store theme versions. Read-only: decisions are POSTs to the approve and reject
    views (CSRF-checked by admin_view), each calling store_services, which checks the reviewer again and audits."""
    list_display = ('theme_name', 'version', 'status', 'owner_schema', 'submitted_at', 'uploaded_by_id',
                    'reviewed_at')
    list_display_links = ('theme_name', 'version')
    list_filter = (ReviewStatusFilter,)
    list_select_related = ('theme', 'theme__owner_tenant')
    list_per_page = 50
    show_full_result_count = False
    actions = None
    search_fields = ()

    # --- access: deny by default ---

    def has_module_permission(self, request):
        return can_review(request)

    def has_view_permission(self, request, obj=None):
        return can_review(request)

    def has_change_permission(self, request, obj=None):
        return can_review(request)

    def has_add_permission(self, request, *args):
        return False

    def has_delete_permission(self, request, obj=None):
        return False

    def get_readonly_fields(self, request, obj=None):
        return [field.name for field in self.model._meta.fields]

    def save_model(self, request, obj, form, change):  # never: changes go through store_services only
        raise PermissionDenied

    def _reviewable(self):
        return (StoreThemeReview.objects.filter(theme__tier=Theme.TIER_STORE, status__in=REVIEW_STATUSES)
                .select_related('theme', 'theme__owner_tenant'))

    def get_queryset(self, request):
        # The list never needs the (large) manifest or report.
        return self._reviewable().defer('manifest', 'review_report')

    def get_ordering(self, request):
        # The queue oldest first (as store_services.review_queue); decided versions newest decision first.
        if review_status(request) == ThemeVersion.STATUS_SUBMITTED:
            return ('submitted_at', 'pk')
        return ('-reviewed_at', '-pk')

    @admin.display(description='theme', ordering='theme__name')
    def theme_name(self, obj):
        return obj.theme.name

    @admin.display(description='store schema', ordering='theme__owner_tenant__schema_name')
    def owner_schema(self, obj):
        return obj.theme.owner_tenant.schema_name if obj.theme.owner_tenant_id else '-'

    # --- views ---

    def get_urls(self):
        info = self.model._meta.app_label, self.model._meta.model_name
        view = self.admin_site.admin_view
        return [
            path('<int:object_id>/approve/', view(self.approve_view), name='%s_%s_approve' % info),
            path('<int:object_id>/reject/', view(self.reject_view), name='%s_%s_reject' % info),
            path('<int:object_id>/sandbox/', view(self.sandbox_view), name='%s_%s_sandbox' % info),
            path('<int:object_id>/takedown/', view(self.takedown_view), name='%s_%s_takedown' % info),
        ] + super().get_urls()

    def _version(self, request, object_id):
        if not can_review(request):
            raise PermissionDenied
        version = self._reviewable().filter(pk=object_id).first()
        if version is None:
            raise Http404
        return version

    def _detail_url(self, version):
        return reverse('admin:themes_storethemereview_change', args=(version.pk,))

    def changelist_view(self, request, extra_context=None):
        if not can_review(request):
            raise PermissionDenied
        store_services.review_queue(user=request.user)  # the service-layer check, and the audit line
        return super().changelist_view(request, extra_context)

    def change_view(self, request, object_id, form_url='', extra_context=None):
        if request.method != 'GET':
            return HttpResponseNotAllowed(['GET'])
        try:
            object_id = int(object_id)
        except (TypeError, ValueError):
            raise Http404
        version = self._version(request, object_id)
        return self._render_detail(request, version, RejectForm())

    def _render_detail(self, request, version, reject_form, status=200, takedown_form=None):
        theme, owner = version.theme, version.theme.owner_tenant
        store_services._require_platform_reviewer(request.user, 'review_view', theme=theme.name,
                                                  version=version.version, target_id=version.pk)
        audit('review_view', theme=theme.name, version=version.version, user=request.user,
              schema=getattr(owner, 'schema_name', None), target_id=version.pk)
        context = {
            **self.admin_site.each_context(request),
            'title': f'Review {theme.name}@{version.version}',
            'opts': self.model._meta,
            'version': version,
            'theme': theme,
            'owner_schema': getattr(owner, 'schema_name', '-'),
            'report': report_context(version.review_report),
            'reject_form': reject_form,
            'is_submitted': version.status == ThemeVersion.STATUS_SUBMITTED,
            'can_sandbox': version.status in (ThemeVersion.STATUS_SUBMITTED, ThemeVersion.STATUS_APPROVED),
            'can_takedown': version.status != ThemeVersion.STATUS_REVOKED,
            'takedown_form': takedown_form or TakedownForm(),
        }
        return TemplateResponse(request, 'themes/admin/review_detail.html', context, status=status)

    def approve_view(self, request, object_id):
        if request.method != 'POST':
            return HttpResponseNotAllowed(['POST'])
        version = self._version(request, object_id)
        try:
            approved = store_services.approve_store(version, user=request.user)
        except ThemeError as error:
            self.message_user(request, str(error), messages.ERROR)
        else:
            self.message_user(request, f'Approved {approved}. The owning store can now make it live.')
        return HttpResponseRedirect(self._detail_url(version))

    def reject_view(self, request, object_id):
        if request.method != 'POST':
            return HttpResponseNotAllowed(['POST'])
        version = self._version(request, object_id)
        form = RejectForm(request.POST)
        if not form.is_valid():
            return self._render_detail(request, version, form)
        try:
            rejected = store_services.reject(version, form.cleaned_data['note'], user=request.user)
        except ThemeError as error:
            self.message_user(request, str(error), messages.ERROR)
        else:
            self.message_user(request, f'Rejected {rejected}. The store sees your note.')
        return HttpResponseRedirect(self._detail_url(version))

    def takedown_view(self, request, object_id):
        """The incident kill switch (apps.themes.operations.takedown): synchronous, audited, public schema only."""
        from apps.themes.operations import takedown
        if request.method != 'POST':
            return HttpResponseNotAllowed(['POST'])
        if not can_review(request):
            raise PermissionDenied
        version = (StoreThemeReview.objects.filter(theme__tier=Theme.TIER_STORE, pk=object_id)
                   .select_related('theme', 'theme__owner_tenant').first())
        if version is None:
            raise Http404
        form = TakedownForm(request.POST)
        if not form.is_valid():
            return self._render_detail(request, version, RejectForm(), status=400, takedown_form=form)
        try:
            result = takedown(version, user=request.user, reason=form.cleaned_data['reason'])
        except ThemeError as error:
            self.message_user(request, str(error), messages.ERROR)
        else:
            moved = ', '.join(f'{schema}: {outcome}' for schema, outcome, _ in result.repinned) or 'no store pinned'
            level = messages.SUCCESS if result.assets_removed else messages.WARNING
            self.message_user(request, f'Took down {version.theme.name}@{version.version} ({moved}).'
                              + ('' if result.assets_removed else ' Its published files could not be removed: '
                                                                 'take it down again.'), level)
            return HttpResponseRedirect(reverse('admin:themes_storethemereview_changelist'))  # revoked: not listed
        return HttpResponseRedirect(self._detail_url(version))

    def sandbox_view(self, request, object_id):
        if request.method != 'GET':
            return HttpResponseNotAllowed(['GET'])
        version = self._version(request, object_id)
        try:
            url = services.sandbox_preview_url(version, user=request.user)
        except ImproperlyConfigured:
            self.message_user(request, 'The review sandbox store is not set up (THEME_REVIEW_SANDBOX_SCHEMA and its '
                                       'primary domain), so the preview cannot be opened.', messages.ERROR)
        except ThemeError as error:
            self.message_user(request, str(error), messages.ERROR)
        else:
            return HttpResponseRedirect(url)
        return HttpResponseRedirect(self._detail_url(version))
