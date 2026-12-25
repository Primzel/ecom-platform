import oscar.apps.dashboard.apps as apps
from django.apps import apps as django_apps
from django.urls import include, path


class DashboardConfig(apps.DashboardConfig):
    name = 'apps.dashboard'

    def ready(self):
        super(DashboardConfig, self).ready()
        self.configurable_menu_app = django_apps.get_app_config('configurable_menu')
        self.dashboard_payment_app = django_apps.get_app_config('dashboard_payment')
        self.dashboard_banners_app = django_apps.get_app_config('banners')
        self.announcements_app = django_apps.get_app_config('announcements')
        self.store_settings_app = django_apps.get_app_config('settings')
        self.plan_app = django_apps.get_app_config('plan')
        self.integrations_app = django_apps.get_app_config('integrations')

    def get_urls(self):
        from django.contrib.auth import views as auth_views
        from django.contrib.auth.forms import AuthenticationForm

        from apps.dashboard.configurable_menu.views import legacy_redirect
        urls = [
            path('', self.index_view.as_view(), name='index'),
            path('catalogue/', include(self.catalogue_app.urls[0])),
            path('reports/', include(self.reports_app.urls[0])),
            path('orders/', include(self.orders_app.urls[0])),
            path('users/', include(self.users_app.urls[0])),
            path('pages/', include(self.pages_app.urls[0])),
            path('partners/', include(self.partners_app.urls[0])),
            path('offers/', include(self.offers_app.urls[0])),
            path('ranges/', include(self.ranges_app.urls[0])),
            path('reviews/', include(self.reviews_app.urls[0])),
            path('vouchers/', include(self.vouchers_app.urls[0])),
            path('comms/', include(self.comms_app.urls[0])),
            path('shipping/', include(self.shipping_app.urls[0])),
            path('menus/',
                 include((self.configurable_menu_app.urls[0], 'configurable_menu'), namespace='configurable_menu')),
            path('partner-configurable-menu/', legacy_redirect),
            path('partner-configurable-menu/create/', legacy_redirect),
            path('partner-configurable-menu/<int:menu_id>/<path:rest>', legacy_redirect),
            path('payment/',
                 include((self.dashboard_payment_app.urls[0], 'dashboard_payment'), namespace='dashboard_payment')),
            path('login/$',
                 auth_views.LoginView.as_view(template_name='oscar/dashboard/login.html',
                                              authentication_form=AuthenticationForm),
                 name='login'),
            path('logout/$', auth_views.LogoutView.as_view(next_page='/'), name='logout'),
            path('banners/',
                 include((self.dashboard_banners_app.urls[0], 'dashboard_banners'), namespace='dashboard_banners')),
            path('announcement-bar/',
                 include((self.announcements_app.urls[0], 'announcements'), namespace='announcements')),
            path('settings/',
                 include((self.store_settings_app.urls[0], 'store_settings'), namespace='store_settings')),
            path('plan/', include((self.plan_app.urls[0], 'plan'), namespace='plan')),
            # The store's own uploaded themes. Gated by the themes.custom_themes tier feature (subscriptions paths)
            # and checked again in the views and services (staff, feature, custom-theme permissions).
            path('theme/my/', include(('apps.dashboard.store_themes.urls', 'store_themes'), namespace='store_themes')),
            # Storefront theme chooser (apps.themes). Its views are staff-only themselves (deny by default).
            path('theme/', include(('apps.themes.urls', 'themes'), namespace='themes')),
            path('integrations/',
                 include((self.integrations_app.urls[0], 'integrations'), namespace='integrations')),
        ]
        return self.post_process_urls(urls)
