from apps.dashboard.integrations import csp, services, zones


class IntegrationsCspMiddleware:
    """Sets request.csp_nonce for templates, then adds the CSP header to storefront HTML responses.

    The integrations template tags store the zone and tags they rendered on the request, so the header matches
    the page. Pages without the tags get the base policy. Dashboard and admin pages are left unchanged.
    """

    def __init__(self, get_response):
        self.get_response = get_response

    def __call__(self, request):
        request.csp_nonce = csp.new_nonce()
        response = self.get_response(request)
        if 'text/html' not in response.get('Content-Type', ''):
            return response
        zone = zones.zone_for(request, flatpage=getattr(request, 'integrations_flatpage', False) is True)
        claimed = getattr(request, 'integrations_zone', None)
        if claimed:
            # Only the path decides DASHBOARD; a template-claimed DASHBOARD would drop the header, so it counts as PAYMENT.
            zone = zones.stricter(zones.PAYMENT if claimed == zones.DASHBOARD else claimed, zone)
        if zone == zones.DASHBOARD:
            return response
        tags = getattr(request, 'integrations_tags', None) or services.EMPTY_TAGS
        response[csp.header_name()] = csp.build_policy(request.csp_nonce, zone, tags)
        return response
