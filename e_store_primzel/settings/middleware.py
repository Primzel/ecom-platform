# DEBUG from base, not django.conf.settings: reading django.conf here while this package is still importing freezes
# a half-built settings object when the package is imported directly (celery -A e_store_primzel.settings).
from .base import DEBUG

MIDDLEWARE = [
    'middlewares.multitenancy.TenantTemplatesMiddleware',
    'django.middleware.security.SecurityMiddleware',
    'apps.dashboard.integrations.middleware.IntegrationsCspMiddleware',
    'django.contrib.sessions.middleware.SessionMiddleware',
    'django.middleware.common.CommonMiddleware',
    'django.middleware.csrf.CsrfViewMiddleware',
    'django.contrib.auth.middleware.AuthenticationMiddleware',
    'apps.themes.resolver.ActiveThemeMiddleware',  # after tenant, session and auth: previews need the user
    'django.contrib.messages.middleware.MessageMiddleware',
    'django.middleware.clickjacking.XFrameOptionsMiddleware',
    'apps.subscriptions.middleware.TierMiddleware',
    'oscar.apps.basket.middleware.BasketMiddleware',
    'django.contrib.flatpages.middleware.FlatpageFallbackMiddleware',
]

if DEBUG:
    MIDDLEWARE = MIDDLEWARE + [
        'debug_toolbar.middleware.DebugToolbarMiddleware',
        'middlewares.logging.HeadersLoggingMiddleware',
    ]
