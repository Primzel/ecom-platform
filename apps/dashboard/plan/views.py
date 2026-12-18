from django.http import Http404
from django.views.generic import TemplateView
from django_tenants.utils import get_public_schema_name

from apps.dashboard.ajax import StaffRequiredMixin
from apps.subscriptions import status
from apps.subscriptions.models import SubscriptionSettings
from apps.subscriptions.resolver import get_entitlements
from apps.subscriptions.usage import feature_groups, limit_rows


class PlanView(StaffRequiredMixin, TemplateView):
    """Read-only. Store staff can never change their tier from here."""
    template_name = 'oscar/dashboard/plan/plan.html'

    def dispatch(self, request, *args, **kwargs):
        # The public schema has no plan of its own.
        tenant = getattr(request, 'tenant', None)
        if tenant is None or tenant.schema_name == get_public_schema_name():
            raise Http404
        return super().dispatch(request, *args, **kwargs)

    def get_context_data(self, **kwargs):
        ctx = super().get_context_data(**kwargs)
        tenant = self.request.tenant
        entitlements = get_entitlements(tenant)
        suspended = entitlements.status == status.SUSPENDED
        ctx.update(entitlements=entitlements, suspended=suspended,
                   limit_rows=[] if suspended else limit_rows(tenant, entitlements),
                   feature_groups=feature_groups(entitlements), upgrade_url=SubscriptionSettings.load().upgrade_url)
        return ctx
