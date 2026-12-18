from django.urls import path
from django.utils.translation import gettext_lazy as _
from oscar.core.application import OscarDashboardConfig


class ConfigurableMenuConfig(OscarDashboardConfig):
    name = 'apps.dashboard.configurable_menu'
    label = 'configurable_menu'
    verbose_name = _('Configurable Menu')
    namespace = 'configurable_menu'
    # Staff only. Menus are store-wide, so partner dashboard access must not grant them.
    default_permissions = ['is_staff']
    permissions_map = {}

    def get_urls(self):
        from apps.dashboard.configurable_menu import views
        urls = [
            path('', views.MenuListView.as_view(), name='menu-list'),
            path('create/', views.MenuCreateView.as_view(), name='menu-create'),
            path('link-targets/', views.LinkTargetsView.as_view(), name='link-targets'),
            path('<int:menu_id>/', views.MenuEditorView.as_view(), name='menu-editor'),
            path('<int:menu_id>/update/', views.MenuUpdateView.as_view(), name='menu-update'),
            path('<int:menu_id>/delete/', views.MenuDeleteView.as_view(), name='menu-delete'),
            path('<int:menu_id>/tree/', views.MenuTreeView.as_view(), name='menu-tree'),
            path('<int:menu_id>/preview/', views.MenuPreviewView.as_view(), name='menu-preview'),
            path('<int:menu_id>/items/', views.ItemCreateView.as_view(), name='item-create'),
            path('<int:menu_id>/items/<int:item_id>/', views.ItemUpdateView.as_view(), name='item-update'),
            path('<int:menu_id>/items/<int:item_id>/move/', views.ItemMoveView.as_view(), name='item-move'),
            path('<int:menu_id>/items/<int:item_id>/delete/', views.ItemDeleteView.as_view(), name='item-delete'),
            path('<int:menu_id>/items/<int:item_id>/image/', views.ItemImageView.as_view(), name='item-image'),
        ]
        return self.post_process_urls(urls)
