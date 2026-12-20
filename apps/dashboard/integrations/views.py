"""Integrations dashboard pages. Server-rendered forms; every write goes through services."""
from django.contrib import messages
from django.contrib.auth import get_user_model
from django.core.exceptions import PermissionDenied
from django.db import connection
from django.http import Http404
from django.shortcuts import get_object_or_404, redirect, render
from django.utils.translation import gettext as _
from django.views import View
from django.views.generic import ListView

from apps.dashboard.ajax import ActionError, InvalidData
from apps.dashboard.integrations import catalog, services
from apps.dashboard.integrations.constants import FEATURE_CATALOG, FEATURE_SCRIPTS, PERM_INTEGRATIONS, PERM_SCRIPTS
from apps.dashboard.integrations.forms import ConsentForm, CustomScriptForm, IntegrationForm
from apps.dashboard.integrations.models import ConsentSettings, CustomScript, Integration, IntegrationEvent
from apps.subscriptions.guards import FeatureDisabled
from apps.subscriptions.resolver import has_feature

NS = 'dashboard:integrations:'
T = 'oscar/dashboard/integrations/'


class PermissionMixin:
    """Deny unless active staff with any of `permissions`. Also enforced by permissions_map and by services."""
    permissions = ()

    def dispatch(self, request, *args, **kwargs):
        user = request.user
        if not (user.is_authenticated and user.is_active and user.is_staff
                and any(user.has_perm(perm) for perm in self.permissions)):
            if user.is_authenticated:
                services.record_denial(user, 'permission', permission=request.resolver_match.url_name)
            raise PermissionDenied
        return super().dispatch(request, *args, **kwargs)


def _may_edit(user, provider):
    """Custom-code providers (GTM) also need the custom scripts permission and entitlement."""
    if not provider.custom_code:
        return True
    return user.has_perm(PERM_SCRIPTS) and has_feature(connection.tenant, FEATURE_SCRIPTS)


def _check_custom_code(request, provider):
    """View-layer check for custom-code providers; services check again. Each denial is audited once."""
    if not provider.custom_code:
        return
    if not request.user.has_perm(PERM_SCRIPTS):
        services.record_denial(request.user, 'permission', permission=PERM_SCRIPTS)
        raise PermissionDenied
    if not has_feature(connection.tenant, FEATURE_SCRIPTS):
        services.record_denial(request.user, 'feature', feature=FEATURE_SCRIPTS)
        raise FeatureDisabled(FEATURE_SCRIPTS)


def _apply_errors(form, errors):
    for field, field_messages in errors.items():
        for message in field_messages:
            form.add_error(field if field in form.fields else None, message)


class IntegrationListView(PermissionMixin, View):
    permissions = (PERM_INTEGRATIONS,)
    http_method_names = ['get']

    def get(self, request):
        return self.render_page(request)

    def render_page(self, request, bound=None, status=200):
        rows = {row.provider: row for row in Integration.objects.all()}
        cards = []
        for provider in catalog.all_providers():
            row = rows.get(provider.key)
            if bound is not None and bound.provider.key == provider.key:
                form = bound
            else:
                form = IntegrationForm(provider, initial=IntegrationForm.initial_for(provider, row))
            cards.append({'provider': provider, 'form': form, 'row': row,
                          'editable': _may_edit(request.user, provider)})
        return render(request, T + 'integration_list.html', {'cards': cards}, status=status)


class IntegrationUpdateView(IntegrationListView):
    http_method_names = ['post']

    def post(self, request, provider):
        provider = catalog.get(provider)
        if provider is None:
            raise Http404
        _check_custom_code(request, provider)
        form = IntegrationForm(provider, request.POST)
        if not form.is_valid():
            return self.render_page(request, bound=form, status=400)
        try:
            services.save_integration(provider.key, form.service_data(), form.cleaned_data['version'], request.user)
        except InvalidData as error:
            _apply_errors(form, error.errors)
            return self.render_page(request, bound=form, status=400)
        except services.StaleError as error:
            messages.error(request, error.message)
            return redirect(NS + 'integration-list')
        messages.success(request, _('%(name)s saved.') % {'name': provider.label})
        return redirect(NS + 'integration-list')


class ScriptListView(PermissionMixin, ListView):
    permissions = (PERM_SCRIPTS,)
    template_name = T + 'script_list.html'
    context_object_name = 'scripts'

    def get_queryset(self):
        return CustomScript.objects.select_related('updated_by').order_by('display_order', 'pk')


class ScriptFormView(PermissionMixin, View):
    permissions = (PERM_SCRIPTS,)
    http_method_names = ['get', 'post']

    def get(self, request, script_id=None):
        script = get_object_or_404(CustomScript, pk=script_id) if script_id is not None else None
        return self.render_page(request, CustomScriptForm(initial=CustomScriptForm.initial_for(script)), script)

    def post(self, request, script_id=None):
        script = get_object_or_404(CustomScript, pk=script_id) if script_id is not None else None
        form = CustomScriptForm(request.POST)
        if not form.is_valid():
            return self.render_page(request, form, script, status=400)
        data, acknowledged = form.service_data(), form.cleaned_data['acknowledge']
        try:
            if script is None:
                services.create_script(data, request.user, acknowledged)
            else:
                services.update_script(script.pk, form.cleaned_data['version'], data, request.user, acknowledged)
        except InvalidData as error:
            _apply_errors(form, error.errors)
            return self.render_page(request, form, script, status=400)
        except CustomScript.DoesNotExist:
            raise Http404
        except ActionError as error:
            form.add_error(None, str(error))
            return self.render_page(request, form, script, status=400)
        except services.StaleError as error:
            messages.error(request, error.message)
            return redirect(NS + 'script-list')
        messages.success(request, _('Script saved.'))
        return redirect(NS + 'script-list')

    def render_page(self, request, form, script, status=200):
        return render(request, T + 'script_form.html', {'form': form, 'script': script}, status=status)


class ScriptDeleteView(PermissionMixin, View):
    permissions = (PERM_SCRIPTS,)
    http_method_names = ['get', 'post']

    def get(self, request, script_id):
        script = get_object_or_404(CustomScript, pk=script_id)
        return render(request, T + 'script_confirm_delete.html', {'script': script})

    def post(self, request, script_id):
        try:
            services.delete_script(script_id, request.POST.get('version'), request.user)
        except CustomScript.DoesNotExist:
            raise Http404
        except services.StaleError as error:
            messages.error(request, error.message)
            return redirect(NS + 'script-list')
        messages.success(request, _('Script deleted.'))
        return redirect(NS + 'script-list')


class ConsentView(PermissionMixin, View):
    permissions = (PERM_INTEGRATIONS,)
    http_method_names = ['get', 'post']

    def get(self, request):
        form = ConsentForm(initial=ConsentForm.initial_for(ConsentSettings.current()))
        return render(request, T + 'consent.html', {'form': form})

    def post(self, request):
        form = ConsentForm(request.POST)
        if form.is_valid():
            data = {name: form.cleaned_data[name] for name in ('banner_enabled', 'banner_text', 'privacy_url',
                                                                'reprompt')}
            try:
                services.save_consent(data, form.cleaned_data['version'], request.user)
            except InvalidData as error:
                _apply_errors(form, error.errors)
            except services.StaleError as error:
                messages.error(request, error.message)
                return redirect(NS + 'consent')
            else:
                messages.success(request, _('Cookie consent settings saved.'))
                return redirect(NS + 'consent')
        return render(request, T + 'consent.html', {'form': form}, status=400)


class ActivityView(PermissionMixin, ListView):
    """Either permission, and either entitlement: TierMiddleware does not gate this path (see subscriptions.paths)."""
    permissions = (PERM_INTEGRATIONS, PERM_SCRIPTS)
    template_name = T + 'activity.html'
    context_object_name = 'events'
    paginate_by = 50

    def get(self, request, *args, **kwargs):
        tenant = connection.tenant
        if not (has_feature(tenant, FEATURE_CATALOG) or has_feature(tenant, FEATURE_SCRIPTS)):
            services.record_denial(request.user, 'feature', feature=FEATURE_CATALOG)
            raise FeatureDisabled(FEATURE_CATALOG)  # TierMiddleware turns this into the upgrade page
        return super().get(request, *args, **kwargs)

    def get_queryset(self):
        return IntegrationEvent.objects.order_by('-created_at', '-pk')

    def get_context_data(self, **kwargs):
        ctx = super().get_context_data(**kwargs)
        ids = {event.actor_user_id for event in ctx['events'] if event.actor_user_id}
        names = dict(get_user_model().objects.filter(pk__in=ids).values_list('pk', 'username'))
        for event in ctx['events']:
            event.actor_name = names.get(event.actor_user_id, '-')
        return ctx
