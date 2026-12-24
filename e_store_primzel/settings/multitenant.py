
TENANT_MODEL = "multitenancy.Tenant"
TENANT_DOMAIN_MODEL = "multitenancy.Domain"

# Theme static files are no longer collected per tenant: they ship inside theme packages and are served from
# THEME_ASSET_URL (apps.themes). Platform and app static files still go through collectstatic.

STATICFILES_STORAGE = "django_tenants.staticfiles.storage.TenantStaticFilesStorage"
MULTITENANT_RELATIVE_STATIC_ROOT = ""  # (default: create sub-directory for each tenant)
DEFAULT_FILE_STORAGE = "django_tenants.files.storage.TenantFileSystemStorage"

STORAGES = {
    'default': {
        'BACKEND': DEFAULT_FILE_STORAGE,
    },
    'staticfiles': {
        'BACKEND': STATICFILES_STORAGE,
    },
}