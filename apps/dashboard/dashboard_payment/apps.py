from django.utils.translation import gettext_lazy as _

from oscar.core.application import OscarDashboardConfig


class PaymentDashboardConfig(OscarDashboardConfig):
    label = 'dashboard_payment'
    name = 'apps.dashboard.dashboard_payment'
    verbose_name = _('Payment dashboard')
    namespace = 'dashboard_payment'

    default_permissions = ['is_staff', 'payment.view_payments_dashboard']
    permissions_map = {}

    def get_urls(self):
        return self.post_process_urls([])
