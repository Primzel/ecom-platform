from django.urls import path
from django.utils.translation import gettext_lazy as _
from oscar.core.application import OscarDashboardConfig


class PlanConfig(OscarDashboardConfig):
    name = 'apps.dashboard.plan'
    label = 'plan'
    verbose_name = _('Plan & usage')
    namespace = 'plan'
    default_permissions = ['is_staff']
    permissions_map = {}

    def get_urls(self):
        from apps.dashboard.plan.views import PlanView
        return self.post_process_urls([path('', PlanView.as_view(), name='plan')])
