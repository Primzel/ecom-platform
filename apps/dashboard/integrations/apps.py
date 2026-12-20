from django.utils.translation import gettext_lazy as _
from oscar.core.application import OscarDashboardConfig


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

    def ready(self):
        super().ready()
        from apps.dashboard.integrations import signals  # noqa: F401 (connects receivers)
