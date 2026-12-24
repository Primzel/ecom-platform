from apps.dashboard.integrations import csp, services, zones
from apps.themes.models import Theme


class IntegrationsCspMiddleware:
    """Sets request.csp_nonce for templates, then adds the CSP header to storefront HTML responses.

    The integrations template tags store the zone and tags they rendered on the request, so the header matches
    the page. Pages without the tags get the base policy. Dashboard and admin pages are left unchanged.

    Store-tier themes (csp.store_theme_policy): this middleware sits outside ActiveThemeMiddleware, so it reads
    the served version from the request contract that middleware leaves behind (`theme_served_tier`,
    `theme_served_version_id`, `theme_preview_js_version_id`, `theme_review_sandbox`), never the theme context.
    Platform and partner pages read nothing more and get exactly the policy they always had.

    A streaming response (or one not yet rendered) renders its templates after this runs, outside the theme context,
    so its served version is unverified: it is treated as store-tier (enforcing header), and a dashboard-capable
    session or the PAYMENT zone gets the restricted script-src with no store prefix.

    Every store-tier policy also carries form-action (csp.store_form_action), with base-uri 'self' and object-src
    'none' as every policy does.

    Reviewer sandbox renders also get `Referrer-Policy: no-referrer`, so signed review links never leak in Referer.

    Dashboard and admin HTML pages get no script policy (unchanged) but can never be framed (`frame-ancestors 'none'`,
    `X-Frame-Options: DENY`) and are cut off from other windows' openers (`Cross-Origin-Opener-Policy: same-origin`),
    which limits what a storefront tab could do to a staff tab (AC-6, SC-7; see dashboard_headers).
    """

    def __init__(self, get_response):
        self.get_response = get_response

    def __call__(self, request):
        request.csp_nonce = csp.new_nonce()
        response = self.get_response(request)
        if getattr(request, 'theme_review_sandbox', False) is True:
            response['Referrer-Policy'] = 'no-referrer'  # the strictest value: replaces any other
        if 'text/html' not in response.get('Content-Type', '') or getattr(response, 'csp_sandboxed', False) is True:
            return response  # not a page, or an uploaded theme file the view sandboxed ("sandbox; default-src 'none'")
        zone = zones.zone_for(request, flatpage=getattr(request, 'integrations_flatpage', False) is True)
        claimed = getattr(request, 'integrations_zone', None)
        if claimed:
            # Only the path decides DASHBOARD; a template-claimed DASHBOARD would drop the header, so it counts as PAYMENT.
            zone = zones.stricter(zones.PAYMENT if claimed == zones.DASHBOARD else claimed, zone)
        if zone == zones.DASHBOARD:
            return dashboard_headers(response)
        tags = getattr(request, 'integrations_tags', None) or services.EMPTY_TAGS
        verified = not getattr(response, 'streaming', False) and getattr(response, 'is_rendered', True)
        if verified and getattr(request, 'theme_served_tier', None) != Theme.TIER_STORE:
            response[csp.header_name()] = csp.build_policy(request.csp_nonce, zone, tags)
            return response
        response[csp.header_name(store_tier=True)] = csp.store_theme_policy(request, request.csp_nonce, zone, tags,
                                                                            verified=verified)
        return response


def dashboard_headers(response):
    """Dashboard and admin HTML: unframeable, and opened in their own browsing-context group. The few dashboard previews
    the dashboard frames itself (xframe_options_sameorigin: banner and menu previews) stay frameable by this origin
    only. A view that already set its own Content-Security-Policy keeps it (frame-ancestors is added to it)."""
    same_origin = response.get('X-Frame-Options', '').upper() == 'SAMEORIGIN'
    response['X-Frame-Options'] = 'SAMEORIGIN' if same_origin else 'DENY'
    ancestors = "frame-ancestors 'self'" if same_origin else "frame-ancestors 'none'"
    response['Cross-Origin-Opener-Policy'] = 'same-origin'
    existing = response.get('Content-Security-Policy')
    if not existing:
        response['Content-Security-Policy'] = ancestors
    elif 'frame-ancestors' not in existing:
        response['Content-Security-Policy'] = existing.rstrip('; ') + '; ' + ancestors
    return response
