from django.urls import path
from django.utils.translation import gettext_lazy as _
from oscar.core.application import OscarDashboardConfig

VIEW = ['is_staff', 'payment.view_payments_dashboard']
CHANGE = ['is_staff', 'payment.change_paymentmethod']


class PaymentDashboardConfig(OscarDashboardConfig):
    label = 'dashboard_payment'
    name = 'apps.dashboard.dashboard_payment'
    verbose_name = _('Payment dashboard')
    namespace = 'dashboard_payment'

    # Any URL not in the map needs the view permission. The views and services check again.
    default_permissions = VIEW
    permissions_map = {
        'overview': VIEW,
        'payment-list': VIEW,
        'payment-detail': VIEW,
        'payment-method-list': CHANGE,
        'payment-method-create': CHANGE,
        'payment-method-update': CHANGE,
        'payment-method-toggle': CHANGE,
    }

    def get_urls(self):
        from apps.dashboard.dashboard_payment import views
        urls = [
            path('', views.PaymentsOverviewView.as_view(), name='overview'),
            path('payments/', views.PaymentListView.as_view(), name='payment-list'),
            path('payments/<int:pk>/', views.PaymentDetailView.as_view(), name='payment-detail'),
            path('payment-methods/', views.PaymentMethodListView.as_view(), name='payment-method-list'),
            path('payment-methods/create/', views.PaymentMethodCreateView.as_view(), name='payment-method-create'),
            path('payment-methods/<int:pk>/edit/', views.PaymentMethodUpdateView.as_view(),
                 name='payment-method-update'),
            path('payment-methods/<int:pk>/toggle-active/', views.PaymentMethodToggleView.as_view(),
                 name='payment-method-toggle'),
        ]
        return self.post_process_urls(urls)
