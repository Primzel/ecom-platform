from django.urls import path
from django.utils.translation import gettext_lazy as _
from oscar.core.application import OscarDashboardConfig


class BannersConfig(OscarDashboardConfig):
    name = 'apps.dashboard.banners'
    verbose_name = _('Banners')
    namespace = 'banners'
    # Staff only, for every URL (including the unnamed legacy redirects).
    default_permissions = ['is_staff']
    permissions_map = {}

    def get_urls(self):
        from apps.dashboard.banners import views
        urls = [
            path('', views.BannerListView.as_view(), name='banner-list'),
            path('create/', views.BannerCreateView.as_view(), name='banner-create'),
            path('<int:banner_id>/', views.BannerEditorView.as_view(), name='banner-editor'),
            path('<int:banner_id>/update/', views.BannerUpdateView.as_view(), name='banner-update'),
            path('<int:banner_id>/delete/', views.BannerDeleteView.as_view(), name='banner-delete'),
            path('<int:banner_id>/preview/', views.BannerPreviewView.as_view(), name='banner-preview'),
            path('<int:banner_id>/slides/', views.SlideListView.as_view(), name='slide-list'),
            path('<int:banner_id>/slides/reorder/', views.SlideReorderView.as_view(), name='slide-reorder'),
            path('<int:banner_id>/slides/<int:slide_id>/', views.SlideUpdateView.as_view(), name='slide-update'),
            path('<int:banner_id>/slides/<int:slide_id>/image/', views.SlideImageView.as_view(), name='slide-image'),
            path('<int:banner_id>/slides/<int:slide_id>/delete/', views.SlideDeleteView.as_view(),
                 name='slide-delete'),
            # Old form pages, from before the editor.
            path('<int:banner_id>/slide/', views.legacy_redirect),
            path('<int:banner_id>/slide/<int:pk>/update', views.legacy_redirect),
            path('<int:banner_id>/slide/<int:pk>/delete/', views.legacy_redirect),
        ]
        return self.post_process_urls(urls)
