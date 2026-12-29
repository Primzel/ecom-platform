from django.urls import path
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
        from apps.dashboard.settings import views
        urls = [
            path('', views.StoreSettingsView.as_view(), name='store-settings'),
            path('data/', views.SettingsDataView.as_view(), name='store-settings-data'),
            path('logo/', views.LogoView.as_view(), name='store-settings-logo'),
            path('mail/', views.MailSettingsView.as_view(), name='store-settings-mail'),
            path('test-email/', views.TestEmailView.as_view(), name='store-settings-test-email'),
            path('currency/', views.CurrencyChangeView.as_view(), name='store-settings-currency'),
            path('currency/preview/', views.CurrencyPreviewView.as_view(), name='store-settings-currency-preview'),
            path('footer/', views.FooterSettingsView.as_view(), name='store-settings-footer'),
            path('footer/data/', views.FooterDataView.as_view(), name='store-settings-footer-data'),
        ]
        return self.post_process_urls(urls)
