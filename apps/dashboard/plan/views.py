from django.views.generic import TemplateView

from apps.dashboard.ajax import StaffRequiredMixin
from apps.subscriptions.models import SubscriptionSettings
from apps.subscriptions.resolver import get_entitlements
from apps.subscriptions.usage import banner_for, feature_groups, limit_rows


class PlanView(StaffRequiredMixin, TemplateView):
    """Read-only. Store staff can never change their tier from here."""
    template_name = 'oscar/dashboard/plan/plan.html'

    def get_context_data(self, **kwargs):
        ctx = super().get_context_data(**kwargs)
        tenant = self.request.tenant
        entitlements = get_entitlements(tenant)
        ctx.update(entitlements=entitlements, limit_rows=limit_rows(tenant, entitlements),
                   feature_groups=feature_groups(entitlements), banner=banner_for(tenant, entitlements),
                   upgrade_url=SubscriptionSettings.load().upgrade_url)
        return ctx
