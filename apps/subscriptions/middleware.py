from django.contrib import messages
from django.shortcuts import redirect, render
from django.utils.http import url_has_allowed_host_and_scheme
from django_tenants.utils import get_public_schema_name

from apps.subscriptions import registry, status
from apps.subscriptions.guards import FeatureDisabled, LimitReached
from apps.subscriptions.paths import dashboard_root, feature_for_path, is_always_allowed
from apps.subscriptions.resolver import get_entitlements


def upgrade_response(request, key):
    from apps.subscriptions.models import SubscriptionSettings
    definition = registry.get(key)
    return render(request, 'subscriptions/upgrade.html', {
        'feature_label': definition.label if definition else key,
        'upgrade_url': SubscriptionSettings.load().upgrade_url,
    }, status=403)


class TierMiddleware:
    """Place after AuthenticationMiddleware and MessageMiddleware."""

    def __init__(self, get_response):
        self.get_response = get_response

    def __call__(self, request):
        tenant = getattr(request, 'tenant', None)
        if tenant is None or tenant.schema_name == get_public_schema_name():
            return self.get_response(request)
        entitlements = get_entitlements(tenant)
        request.entitlements = entitlements
        path = request.path_info

        if entitlements.status == status.SUSPENDED and not is_always_allowed(path):
            user = request.user
            if path.startswith(dashboard_root()) and user.is_authenticated and user.is_staff:
                return redirect('dashboard:plan:plan')
            return render(request, 'subscriptions/store_unavailable.html', status=503)

        key = feature_for_path(path)
        if key and not entitlements.has_feature(key):
            return upgrade_response(request, key)
        return self.get_response(request)

    def process_exception(self, request, exception):
        if isinstance(exception, FeatureDisabled):
            return upgrade_response(request, exception.key)
        if isinstance(exception, LimitReached) and request.path_info.startswith(dashboard_root()):
            messages.error(request, exception.messages[0])
            referer = request.META.get('HTTP_REFERER', '')
            if url_has_allowed_host_and_scheme(referer, allowed_hosts={request.get_host()},
                                               require_https=request.is_secure()):
                return redirect(referer)
            return redirect('dashboard:index')
        return None
