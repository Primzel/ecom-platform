import logging
from functools import wraps

from django.conf import settings
from django.core import checks
from django.core.exceptions import PermissionDenied
from django.utils.translation import gettext_lazy as _
from oscar.core.application import OscarDashboardConfig

logger = logging.getLogger('primzel.integrations')


def _audit_denial(user, object_type, **details):
    from apps.dashboard.integrations import services
    services.record_denial(user, object_type, **details)


def _on_feature_blocked(sender, request=None, feature='', **kwargs):
    """Entitlement denial made by the tier middleware before the view ran. Never raises."""
    try:
        user = getattr(request, 'user', None)
        if str(feature).startswith('integrations.') and user is not None and user.is_authenticated:
            _audit_denial(user, 'feature', feature=str(feature))
    except Exception as error:  # noqa: BLE001 (auditing must not break the response)
        logger.error('denial_audit_failed error=%s', type(error).__name__)


def check_csp_mode(app_configs, **kwargs):
    """A bad INTEGRATIONS_CSP_MODE fails `manage.py check` (and migrate, runserver) instead of every storefront page."""
    from apps.dashboard.integrations.csp import MODES
    mode = getattr(settings, 'INTEGRATIONS_CSP_MODE', None)
    if mode in MODES:
        return []
    return [checks.Error('INTEGRATIONS_CSP_MODE must be one of: ' + ', '.join(MODES),
                         hint='Set the INTEGRATIONS_CSP_MODE environment variable to report-only or enforce.',
                         id='integrations.E001')]


def check_theme_assets_outside_static(app_configs, **kwargs):
    """THEME_ASSET_URL under STATIC_URL would let the staff-safe CSP's STATIC_URL source admit store theme JS."""
    from apps.dashboard.integrations.csp import assets_overlap_static
    if not assets_overlap_static():
        return []
    return [checks.Error('THEME_ASSET_URL must not be under STATIC_URL.',
                         hint='Serve theme assets from their own path or host (default /theme-assets/).',
                         id='integrations.E002')]


class IntegrationsConfig(OscarDashboardConfig):
    name = 'apps.dashboard.integrations'
    label = 'integrations'
    verbose_name = _('Integrations')
    namespace = 'integrations'
    default_permissions = ['is_staff']
    _INTEGRATIONS = ['is_staff', 'integrations.manage_integrations']
    _SCRIPTS = ['is_staff', 'integrations.manage_custom_scripts']
    permissions_map = {
        'integration-list': _INTEGRATIONS,
        'integration-update': _INTEGRATIONS,
        'consent': _INTEGRATIONS,
        'script-list': _SCRIPTS,
        'script-create': _SCRIPTS,
        'script-update': _SCRIPTS,
        'script-delete': _SCRIPTS,
        'activity': (_INTEGRATIONS, _SCRIPTS),
    }

    def get_urls(self):
        from django.urls import path

        from apps.dashboard.integrations import views
        urls = [
            path('', views.IntegrationListView.as_view(), name='integration-list'),
            path('providers/<slug:provider>/', views.IntegrationUpdateView.as_view(), name='integration-update'),
            path('consent/', views.ConsentView.as_view(), name='consent'),
            path('activity/', views.ActivityView.as_view(), name='activity'),
            path('scripts/', views.ScriptListView.as_view(), name='script-list'),
            path('scripts/new/', views.ScriptFormView.as_view(), name='script-create'),
            path('scripts/<int:script_id>/', views.ScriptFormView.as_view(), name='script-update'),
            path('scripts/<int:script_id>/delete/', views.ScriptDeleteView.as_view(), name='script-delete'),
        ]
        return self.post_process_urls(urls)

    def get_url_decorator(self, pattern):
        decorator = super().get_url_decorator(pattern)
        if decorator is None:
            return None
        url_name = pattern.name

        def audited(view):
            def reached(request, *args, **kwargs):
                request._integrations_permission_ok = True
                return view(request, *args, **kwargs)

            protected = decorator(reached)

            @wraps(view)
            def wrapper(request, *args, **kwargs):
                try:
                    return protected(request, *args, **kwargs)
                except PermissionDenied:
                    # Only the permission check's own denial; services audit theirs (and entitlement ones).
                    if not getattr(request, '_integrations_permission_ok', False) and request.user.is_authenticated:
                        _audit_denial(request.user, 'permission', permission=url_name)
                    raise
            return wrapper
        return audited

    def ready(self):
        super().ready()
        checks.register(check_csp_mode, checks.Tags.security)
        checks.register(check_theme_assets_outside_static, checks.Tags.security)
        from apps.subscriptions.signals import feature_blocked
        feature_blocked.connect(_on_feature_blocked, dispatch_uid='integrations_feature_blocked')
        from apps.dashboard.integrations import signals  # noqa: F401 (connects receivers)
