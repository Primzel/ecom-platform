from django.urls import path

from apps.themes import views

app_name = 'themes'
urlpatterns = [
    path('', views.ThemeChooserView.as_view(), name='chooser'),
]
