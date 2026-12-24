import logging

from django import template
from django.conf import settings
from django.db import connection
from django.template import TemplateSyntaxError
from django.template.loader_tags import BLOCK_CONTEXT_KEY, BlockNode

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


# --- CSP nonce for platform inline scripts (never available to store themes: integrations_tags is not in
# THEME_STORE_ALLOWED_TAG_LIBRARIES, and the upload lint refuses `csp_nonce` in store templates) -------------------

@register.simple_tag(takes_context=True)
def csp_nonce(context):
    """This request's CSP nonce, read from the real request (Context.request), never from a template variable a
    template could rebind. Empty outside a request: the script is then refused, never admitted."""
    request = getattr(context, 'request', None)
    return getattr(request, 'csp_nonce', '') if request is not None else ''


class ScriptBlockNode(BlockNode):
    """A {% block %} the platform renders inside a nonced <script>. Overrides from store-tier templates (marked by
    apps.themes.safe_template.StoreTierTemplate) are skipped, so the body is always platform code; platform overrides
    and {{ block.super }} work as usual. The upload lint refuses such overrides too (THEME_STORE_SCRIPT_BLOCKS)."""

    def render(self, context):
        block_context = context.render_context.get(BLOCK_CONTEXT_KEY)
        with context.push():
            if block_context is None:
                context['block'] = self
                return self.nodelist.render(context)
            skipped = []
            block = block_context.pop(self.name)
            while block is not None and getattr(block, 'store_tier', False):
                skipped.append(block)
                block = block_context.pop(self.name)
            try:
                if block is None and skipped:  # only store-tier overrides were left: render nothing of theirs
                    return ''
                push = block
                block = self if block is None else block
                block = type(self)(block.name, block.nodelist)  # a copy, so the context isn't shared (as Django)
                block.context = context
                context['block'] = block
                result = block.nodelist.render(context)
                if push is not None:
                    block_context.push(self.name, push)
                return result
            finally:
                for store_block in reversed(skipped):
                    block_context.push(self.name, store_block)


@register.tag('scriptblock')
def do_scriptblock(parser, token):
    """{% scriptblock name %}…{% endscriptblock %}: like {% block %}, for blocks inside a platform <script>."""
    bits = token.contents.split()
    if len(bits) != 2:
        raise TemplateSyntaxError("'scriptblock' takes one argument: the block name.")
    name = bits[1]
    if name not in settings.THEME_STORE_SCRIPT_BLOCKS:
        raise TemplateSyntaxError(f"'scriptblock {name}' must be listed in THEME_STORE_SCRIPT_BLOCKS.")
    loaded = getattr(parser, '__loaded_blocks', None)
    if loaded is None:
        loaded = []
        setattr(parser, '__loaded_blocks', loaded)  # the attribute {% block %} uses for duplicate names
    if name in loaded:
        raise TemplateSyntaxError(f"'scriptblock' tag with name '{name}' appears more than once")
    loaded.append(name)
    nodelist = parser.parse(('endscriptblock',))
    parser.delete_first_token()
    return ScriptBlockNode(name, nodelist)


@register.simple_tag(takes_context=True)
def paypal_auto_submit(context):
    """True when the checkout view saw a PayPal capture (request.checkout_paypal_auto_submit, set by
    apps.checkout.views): gates preview.html's nonced auto-submit script on view data, not on a template variable a
    parent template could rebind with {% with %}."""
    request = getattr(context, 'request', None)
    return getattr(request, 'checkout_paypal_auto_submit', False) is True
