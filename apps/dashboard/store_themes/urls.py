from django.urls import path

from apps.dashboard.store_themes import views

app_name = 'store_themes'
urlpatterns = [
    path('', views.MyThemesView.as_view(), name='my_themes'),
    path('jobs/<uuid:job_id>/', views.JobStatusView.as_view(), name='job_status'),
    path('<int:pk>/', views.VersionDetailView.as_view(), name='version_detail'),
    path('<int:pk>/<slug:action>/', views.VersionActionView.as_view(), name='version_action'),
]
