from django.utils.translation import gettext_lazy as _
from oscar.core.application import OscarDashboardConfig


class SettingsConfig(OscarDashboardConfig):
    name = 'apps.dashboard.settings'
    # The label must stay 'settings': it names the table (settings_setting) and the migration history.
    label = 'settings'
    verbose_name = _('Settings')
    namespace = 'store_settings'
    # Staff only, for every URL.
    default_permissions = ['is_staff']
    permissions_map = {}

    def get_urls(self):
        return self.post_process_urls([])
