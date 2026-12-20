from django.conf import settings

MIDDLEWARE = [
    'middlewares.multitenancy.TenantTemplatesMiddleware',
    'django.middleware.security.SecurityMiddleware',
    'apps.dashboard.integrations.middleware.IntegrationsCspMiddleware',
    'django.contrib.sessions.middleware.SessionMiddleware',
    'django.middleware.common.CommonMiddleware',
    'django.middleware.csrf.CsrfViewMiddleware',
    'django.contrib.auth.middleware.AuthenticationMiddleware',
    'django.contrib.messages.middleware.MessageMiddleware',
    'django.middleware.clickjacking.XFrameOptionsMiddleware',
    'apps.subscriptions.middleware.TierMiddleware',
    'oscar.apps.basket.middleware.BasketMiddleware',
    'django.contrib.flatpages.middleware.FlatpageFallbackMiddleware',
]

if settings.DEBUG:
    MIDDLEWARE = MIDDLEWARE + [
        'debug_toolbar.middleware.DebugToolbarMiddleware',
        'middlewares.logging.HeadersLoggingMiddleware',
    ]
