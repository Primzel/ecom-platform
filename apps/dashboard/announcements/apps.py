from django.urls import path
from django.utils.translation import gettext_lazy as _
from oscar.core.application import OscarDashboardConfig


class AnnouncementsConfig(OscarDashboardConfig):
    name = 'apps.dashboard.announcements'
    label = 'announcements'
    default_auto_field = 'django.db.models.AutoField'
    verbose_name = _('Announcement bar')
    namespace = 'announcements'
    # Staff only, for every URL.
    default_permissions = ['is_staff']
    permissions_map = {}

    def get_urls(self):
        from apps.dashboard.announcements import views
        urls = [
            path('', views.AnnouncementBarView.as_view(), name='announcement-bar'),
            path('data/', views.AnnouncementDataView.as_view(), name='announcement-bar-data'),
        ]
        return self.post_process_urls(urls)
