from django.utils.translation import gettext_lazy as _

FEATURE_CATALOG = 'integrations.catalog'
FEATURE_SCRIPTS = 'integrations.custom_scripts'

PERM_INTEGRATIONS = 'integrations.manage_integrations'
PERM_SCRIPTS = 'integrations.manage_custom_scripts'

PLACEMENT_HEAD, PLACEMENT_BODY_END = 'head', 'body_end'
PLACEMENTS = [(PLACEMENT_HEAD, _('In the page head')), (PLACEMENT_BODY_END, _('At the end of the page'))]

KIND_INLINE, KIND_SRC = 'inline', 'src'
KINDS = [(KIND_INLINE, _('Inline JavaScript')), (KIND_SRC, _('External script URL'))]

NECESSARY, ANALYTICS, MARKETING = 'necessary', 'analytics', 'marketing'
CONSENT_CATEGORIES = [(NECESSARY, _('Necessary (no consent needed)')), (ANALYTICS, _('Analytics')),
                      (MARKETING, _('Marketing'))]

MAX_SCRIPTS = 20
MAX_CODE_BYTES = 20 * 1024
MAX_HOSTS = 10
MAX_URL_LENGTH = 2048

DEFAULT_BANNER_TEXT = _('We use cookies to understand how our store is used and to show relevant ads. '
                        'Choose which cookies you allow.')
