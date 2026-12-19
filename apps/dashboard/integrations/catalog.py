"""Providers the platform knows. Declared in code only: staff pick from this list and enter an ID."""
import re
from dataclasses import dataclass

from django.utils.translation import gettext_lazy as _

from apps.dashboard.integrations.constants import ANALYTICS, MARKETING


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
    # GTM can load any tag, including advertising ones, so it waits for marketing consent.
    Provider('gtm', _('Google Tag Manager'),
             (_field('container_id', _('Container ID'), r'GTM-[A-Z0-9]{4,10}', _('For example GTM-AB12CD3.')),),
             MARKETING,
             ('https://www.googletagmanager.com',),
             ('https://*.google-analytics.com', 'https://*.analytics.google.com', 'https://www.googletagmanager.com'),
             ('https://www.googletagmanager.com',),
             'integrations/providers/gtm.html'),
    Provider('meta_pixel', _('Meta Pixel'),
             (_field('pixel_id', _('Pixel ID'), r'[0-9]{10,20}', _('The numeric ID from Events Manager.')),),
             MARKETING,
             ('https://connect.facebook.net',),
             ('https://www.facebook.com', 'https://connect.facebook.net'),
             (),
             'integrations/providers/meta_pixel.html'),
    Provider('tiktok_pixel', _('TikTok Pixel'),
             (_field('pixel_id', _('Pixel ID'), r'[A-Z0-9]{20}', _('20 capital letters and digits.')),),
             MARKETING,
             ('https://analytics.tiktok.com',),
             ('https://analytics.tiktok.com',),
             (),
             'integrations/providers/tiktok_pixel.html'),
    Provider('hotjar', _('Hotjar'),
             (_field('site_id', _('Site ID'), r'[0-9]{5,10}', _('The numeric site ID.')),),
             ANALYTICS,
             ('https://static.hotjar.com', 'https://script.hotjar.com'),
             ('https://*.hotjar.com', 'https://*.hotjar.io', 'wss://*.hotjar.com'),
             ('https://vars.hotjar.com',),
             'integrations/providers/hotjar.html'),
    Provider('clarity', _('Microsoft Clarity'),
             (_field('project_id', _('Project ID'), r'[a-z0-9]{8,12}', _('Lowercase letters and digits.')),),
             ANALYTICS,
             ('https://www.clarity.ms', 'https://*.clarity.ms'),
             ('https://*.clarity.ms', 'https://c.bing.com'),
             (),
             'integrations/providers/clarity.html'),
]

PROVIDERS = {provider.key: provider for provider in _PROVIDERS}


def get(key):
    return PROVIDERS.get(key)


def all_providers():
    return list(_PROVIDERS)
