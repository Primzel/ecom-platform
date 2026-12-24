"""e_store_primzel URL Configuration

The `urlpatterns` list routes URLs to views. For more information please see:
    https://docs.djangoproject.com/en/1.11/topics/http/urls/
Examples:
Function views
    1. Add an import:  from my_app import views
    2. Add a URL to urlpatterns:  url(r'^$', views.home, name='home')
Class-based views
    1. Add an import:  from other_app.views import Home
    2. Add a URL to urlpatterns:  url(r'^$', Home.as_view(), name='home')
Including another URLconf
    1. Import the include() function: from django.conf.urls import url, include
    2. Add a URL to urlpatterns:  url(r'^blog/', include('blog.urls'))
"""
from django.apps import apps
from django.conf import settings
from django.contrib import admin
from django.contrib.staticfiles.urls import staticfiles_urlpatterns
from django.urls import include, path  # > Django-2.0
from django.views.decorators.csrf import csrf_exempt

from apps.dashboard.integrations.report import csp_report
from primzel.payment_gateways.views import IPNActionView

urlpatterns = [
    # url(r'^i18n/', include('django.conf.urls.i18n')),
    path('i18n/', include('django.conf.urls.i18n')),  # > Django-2.0

    # The Django admin is not officially supported; expect breakage.
    # Nonetheless, it's often useful for debugging.

    # url(r'^admin/', admin.site.urls),
    path('admin/', admin.site.urls),  # > Django-2.0

    path('csp-report/', csp_report, name='csp-report'),

    # url(r'^', include(apps.get_app_config('oscar').urls[0])),
    path('', include(apps.get_app_config('oscar').urls[0])),  # > Django-2.0
    path('ipn/<str:gateway>/<int:payment_event_type_id>/<str:payment_method>/', csrf_exempt(IPNActionView.as_view())),
]
urlpatterns += staticfiles_urlpatterns()

# Unreviewed store theme files, for their uploader (preview) and the platform reviewer (sandbox) only: always routed,
# authorised per request (apps.themes.views.preview_asset). Published (approved) files are served at THEME_ASSET_URL.
from apps.themes.views import preview_asset  # noqa: E402
urlpatterns.insert(0, path('theme-preview-assets/<int:version_id>/<path:path>', preview_asset,
                           name='theme-preview-asset'))

if settings.THEME_SERVE_ASSETS:
    # Dev and test only: theme assets from the local cache. Production serves them with nginx or a CDN.
    from apps.themes.views import dev_asset
    urlpatterns.insert(0, path('theme-assets/<str:name>/<str:version>/<path:path>', dev_asset, name='theme-asset'))

if settings.DEBUG:
    from debug_toolbar.toolbar import debug_toolbar_urls

    urlpatterns = debug_toolbar_urls() + urlpatterns
