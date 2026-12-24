import logging

from django.contrib import messages
from django.http import Http404, HttpResponseForbidden, JsonResponse
from django.shortcuts import redirect, render
from django.utils.http import url_has_allowed_host_and_scheme
from django_tenants.utils import get_public_schema_name

from apps.subscriptions import registry, status
from apps.subscriptions.guards import FeatureDisabled, LimitReached
from apps.subscriptions.hosts import platform_host_allowed
from apps.subscriptions.paths import admin_root, dashboard_root, feature_for_path, is_always_allowed
from apps.subscriptions.resolver import get_entitlements

logger = logging.getLogger('primzel.subscriptions')


def _wants_json(request):
    return ('application/json' in request.headers.get('Accept', '')
            or request.headers.get('X-Requested-With') == 'XMLHttpRequest')


def upgrade_response(request, key):
    """The upsell page; a JSON client (fetch/XHR) gets a 403 with a fixed error code instead of HTML."""
    if _wants_json(request):
        return JsonResponse({'error': 'feature_unavailable'}, status=403)
    from apps.subscriptions.models import SubscriptionSettings
    definition = registry.get(key)
    return render(request, 'subscriptions/upgrade.html', {
        'feature_label': definition.label if definition else key,
        'upgrade_url': SubscriptionSettings.load().upgrade_url,
    }, status=403)


def _is_staff(request):
    user = getattr(request, 'user', None)
    return bool(user is not None and user.is_authenticated and user.is_staff)


def _announce_blocked(request, key):
    from apps.subscriptions.signals import feature_blocked
    try:
        feature_blocked.send(sender=TierMiddleware, request=request, feature=key)
    except Exception as error:  # noqa: BLE001 (a failing listener must not turn the upgrade page into a 500)
        logger.error('feature_blocked_listener_failed error=%s', type(error).__name__)


def _area_root(path):
    """The dashboard or admin root the path sits under, or None for anything else (e.g. the storefront)."""
    for root in (dashboard_root(), admin_root()):
        if root and path.startswith(root):
            return root
    return None


class TierMiddleware:
    """Place after AuthenticationMiddleware, MessageMiddleware and XFrameOptionsMiddleware."""

    def __init__(self, get_response):
        self.get_response = get_response

    def __call__(self, request):
        tenant = getattr(request, 'tenant', None)
        if tenant is None or tenant.schema_name == get_public_schema_name():
            # Unknown hosts land on the public schema: its admin (and login) answers only on platform admin hosts.
            root = admin_root()
            if root and request.path_info.startswith(root) and not platform_host_allowed(request):
                raise Http404
            return self.get_response(request)
        entitlements = get_entitlements(tenant)
        request.entitlements = entitlements
        path = request.path_info

        if entitlements.status == status.SUSPENDED and not is_always_allowed(path):
            if path.startswith(dashboard_root()) and _is_staff(request):
                return redirect('dashboard:plan:plan')
            return render(request, 'subscriptions/store_unavailable.html', status=503)

        key = feature_for_path(path)
        # Only signed-in staff see the upgrade page; anyone else falls through to the view's own login/permission checks.
        if key and not entitlements.has_feature(key) and _is_staff(request):
            _announce_blocked(request, key)
            return upgrade_response(request, key)
        return self.get_response(request)

    def process_exception(self, request, exception):
        root = _area_root(request.path_info)
        if isinstance(exception, FeatureDisabled):
            if root is None:
                return HttpResponseForbidden()
            return upgrade_response(request, exception.key)
        if isinstance(exception, LimitReached) and root is not None:
            messages.error(request, exception.messages[0])
            referer = request.META.get('HTTP_REFERER', '')
            if url_has_allowed_host_and_scheme(referer, allowed_hosts={request.get_host()},
                                               require_https=request.is_secure()):
                return redirect(referer)
            return redirect('dashboard:index' if root == dashboard_root() else 'admin:index')
        return None
