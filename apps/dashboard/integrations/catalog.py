"""Providers the platform knows. Declared in code only: staff pick from this list and enter an ID."""
import re
from dataclasses import dataclass

from django.utils.translation import gettext_lazy as _

from apps.dashboard.integrations.constants import ANALYTICS, MARKETING
from apps.dashboard.integrations.zones import CHECKOUT, GENERAL

# Zones a provider may render in. Payment and dashboard pages never get any provider. Session replay (Hotjar,
# Clarity) and automatic advanced matching (Meta, TikTok) read form input, so they stay off checkout-zone pages
# (sign-in, account, addresses, thank-you); GA4 also runs there, for the checkout and purchase events.
GENERAL_ONLY = frozenset({GENERAL})
GENERAL_AND_CHECKOUT = frozenset({GENERAL, CHECKOUT})


@dataclass(frozen=True)
class Field:
    name: str
    label: str
    pattern: re.Pattern
    help_text: str


@dataclass(frozen=True)
class Provider:
    key: str
    label: str
    fields: tuple
    consent_category: str
    script_sources: tuple
    connect_sources: tuple
    frame_sources: tuple
    template: str
    # Where it may render: services.active_tags and csp.build_policy both filter on this, so the CSP header always
    # lists exactly the providers that rendered.
    zones: frozenset = GENERAL_AND_CHECKOUT
    # True when whoever controls the provider's account can run arbitrary JavaScript on the store (GTM): it then
    # needs the custom scripts permission and entitlement, like a custom script.
    custom_code: bool = False

    def allowed_in(self, zone):
        return zone in self.zones


def _field(name, label, pattern, help_text):
    # ASCII classes only; fullmatch is used everywhere, so no anchors are needed.
    return Field(name, label, re.compile(pattern), help_text)


_PROVIDERS = [
    Provider('ga4', _('Google Analytics 4'),
             (_field('measurement_id', _('Measurement ID'), r'G-[A-Z0-9]{4,12}', _('For example G-AB12CD34EF.')),),
             ANALYTICS,
             ('https://www.googletagmanager.com',),
             ('https://*.google-analytics.com', 'https://*.analytics.google.com', 'https://www.googletagmanager.com'),
             (),
             'integrations/providers/ga4.html'),
    # GTM can load any tag, including advertising ones, so it waits for marketing consent. Whoever controls the
    # container can run any JavaScript: it is custom code (scripts permission and entitlement, general pages only).
    Provider('gtm', _('Google Tag Manager'),
             (_field('container_id', _('Container ID'), r'GTM-[A-Z0-9]{4,10}', _('For example GTM-AB12CD3.')),),
             MARKETING,
             ('https://www.googletagmanager.com',),
             ('https://*.google-analytics.com', 'https://*.analytics.google.com', 'https://www.googletagmanager.com'),
             ('https://www.googletagmanager.com',),
             'integrations/providers/gtm.html', zones=GENERAL_ONLY, custom_code=True),
    Provider('meta_pixel', _('Meta Pixel'),
             (_field('pixel_id', _('Pixel ID'), r'[0-9]{10,20}', _('The numeric ID from Events Manager.')),),
             MARKETING,
             ('https://connect.facebook.net',),
             ('https://www.facebook.com', 'https://connect.facebook.net'),
             (),
             'integrations/providers/meta_pixel.html', zones=GENERAL_ONLY),
    Provider('tiktok_pixel', _('TikTok Pixel'),
             (_field('pixel_id', _('Pixel ID'), r'[A-Z0-9]{20}', _('20 capital letters and digits.')),),
             MARKETING,
             ('https://analytics.tiktok.com',),
             ('https://analytics.tiktok.com',),
             (),
             'integrations/providers/tiktok_pixel.html', zones=GENERAL_ONLY),
    Provider('hotjar', _('Hotjar'),
             (_field('site_id', _('Site ID'), r'[0-9]{5,10}', _('The numeric site ID.')),),
             ANALYTICS,
             ('https://static.hotjar.com', 'https://script.hotjar.com'),
             ('https://*.hotjar.com', 'https://*.hotjar.io', 'wss://*.hotjar.com'),
             ('https://vars.hotjar.com',),
             'integrations/providers/hotjar.html', zones=GENERAL_ONLY),
    Provider('clarity', _('Microsoft Clarity'),
             (_field('project_id', _('Project ID'), r'[a-z0-9]{8,12}', _('Lowercase letters and digits.')),),
             ANALYTICS,
             ('https://www.clarity.ms', 'https://*.clarity.ms'),
             ('https://*.clarity.ms', 'https://c.bing.com'),
             (),
             'integrations/providers/clarity.html', zones=GENERAL_ONLY),
]

PROVIDERS = {provider.key: provider for provider in _PROVIDERS}


def get(key):
    return PROVIDERS.get(key)


def all_providers():
    return list(_PROVIDERS)
