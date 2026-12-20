"""Content-Security-Policy for storefront pages, built from the tags that page is allowed to run."""
import secrets

from django.conf import settings
from django.core.exceptions import ImproperlyConfigured
from django.urls import reverse

from apps.dashboard.integrations import zones

MODES = {'report-only': 'Content-Security-Policy-Report-Only', 'enforce': 'Content-Security-Policy'}


def new_nonce():
    return secrets.token_urlsafe(16)  # 128 bits


def header_name():
    mode = settings.INTEGRATIONS_CSP_MODE
    if mode not in MODES:
        raise ImproperlyConfigured('INTEGRATIONS_CSP_MODE must be one of: ' + ', '.join(MODES))
    return MODES[mode]


def _unique(values):
    return list(dict.fromkeys(values))


def build_policy(nonce, zone, tags):
    base = list(settings.INTEGRATIONS_CSP_BASE_SCRIPT_SOURCES)
    script = ["'self'", "'nonce-{}'".format(nonce)] + base
    connect, frame = ["'self'"], ["'self'"]
    if zone not in (zones.GENERAL, zones.CHECKOUT):  # PAYMENT, and any unknown zone: the strictest policy
        payment = list(settings.INTEGRATIONS_CSP_PAYMENT_SOURCES)
        script, connect, frame = script + payment, connect + payment, frame + payment
    else:
        for provider, _config in tags.integrations:
            if not provider.allowed_in(zone):  # same rule as services.active_tags
                continue
            script += provider.script_sources
            connect += provider.connect_sources
            frame += provider.frame_sources
        if zone == zones.GENERAL:  # custom scripts run on general pages only
            for row in tags.scripts:
                hosts = ['https://' + host for host in row['allowed_hosts']]
                script, connect, frame = script + hosts, connect + hosts, frame + hosts
    directives = [('script-src', script), ('connect-src', connect), ('frame-src', frame),
                  ('object-src', ["'none'"]), ('base-uri', ["'self'"]), ('report-uri', [reverse('csp-report')])]
    return '; '.join('{} {}'.format(name, ' '.join(_unique(values))) for name, values in directives)
