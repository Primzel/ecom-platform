from django.utils.translation import gettext_lazy as _
from oscar.core.application import OscarDashboardConfig


class IntegrationsConfig(OscarDashboardConfig):
    name = 'apps.dashboard.integrations'
    label = 'integrations'
    verbose_name = _('Integrations')
    namespace = 'integrations'
    default_permissions = ['is_staff']
    permissions_map = {}

    def get_urls(self):
        return self.post_process_urls([])

    def ready(self):
        super().ready()
        from apps.dashboard.integrations import signals  # noqa: F401 (connects receivers)
