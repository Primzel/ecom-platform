import logging

from django import template
from django.db import connection

from apps.dashboard.integrations import events, services, zones
from apps.dashboard.integrations.constants import DEFAULT_BANNER_TEXT

register = template.Library()
logger = logging.getLogger('primzel.integrations')


def prepare(context):
    """Work out this page's zone and allowed tags once per request, and keep them for the CSP middleware."""
    request = context.get('request')
    if request is None:
        return None
    if not hasattr(request, 'integrations_tags'):
        # The flatpage fallback runs after URL resolution failed, so only the template knows it is a CMS page. The
        # middleware reads this flag too, so its header matches what rendered; zone_for ignores it on any page that
        # resolved, and on payment and dashboard paths.
        request.integrations_flatpage = 'flatpage' in context
        zone = zones.zone_for(request, flatpage=request.integrations_flatpage)
        tenant = getattr(request, 'tenant', None) or getattr(connection, 'tenant', None)
        request.integrations_zone = zone
        request.integrations_tags = services.active_tags(tenant, zone)
    return request


def _base(request):
    tags = request.integrations_tags
    return {'show': tags.has_any, 'nonce': getattr(request, 'csp_nonce', ''), 'gated': tags.consent['banner_enabled']}


def _events(request, context):
    try:
        return events.page_events(request, context, request.integrations_zone)
    except Exception as exc:  # analytics must never break a page
        logger.warning('integrations_events_failed schema=%s error=%s', connection.schema_name, type(exc).__name__)
        return []


@register.inclusion_tag('integrations/storefront/head.html', takes_context=True)
def integrations_head(context):
    request = prepare(context)
    if request is None:
        return {'show': False}
    data = _base(request)
    tags = request.integrations_tags
    data['providers'] = [{'template': provider.template, 'category': provider.consent_category, 'config': config}
                         for provider, config in tags.integrations]
    data['scripts'] = [s for s in tags.scripts if s['placement'] == 'head']
    return data


@register.inclusion_tag('integrations/storefront/body.html', takes_context=True)
def integrations_body(context):
    request = prepare(context)
    if request is None:
        return {'show': False}
    data = _base(request)
    if not data['show']:
        return data
    tags = request.integrations_tags
    consent = tags.consent
    data.update(
        scripts=[s for s in tags.scripts if s['placement'] == 'body_end'],
        config={'gated': data['gated'], 'consentVersion': consent['consent_version'],
                'providers': {provider.key: provider.consent_category for provider, _ in tags.integrations}},
        events=_events(request, context) if tags.integrations else [],
        banner_text=consent['banner_text'] or DEFAULT_BANNER_TEXT, privacy_url=consent['privacy_url'],
    )
    return data
