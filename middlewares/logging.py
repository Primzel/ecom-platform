import logging
import re

req_log = logging.getLogger('primzel.requests')

# Only these request headers (request.META names) and response headers are logged, with their values. Anything
# else (Cookie, Authorization, Proxy-Authorization, X-CSRFToken, API keys, forwarded client IPs, Referer, ...) is
# logged by name only, so a new or custom header is never written out until someone adds it here on purpose.
SAFE_REQUEST_HEADERS = frozenset([
    'CONTENT_LENGTH', 'CONTENT_TYPE',
    'HTTP_ACCEPT', 'HTTP_ACCEPT_ENCODING', 'HTTP_ACCEPT_LANGUAGE', 'HTTP_CACHE_CONTROL', 'HTTP_CONNECTION',
    'HTTP_HOST', 'HTTP_ORIGIN', 'HTTP_PRAGMA', 'HTTP_SEC_FETCH_DEST', 'HTTP_SEC_FETCH_MODE', 'HTTP_SEC_FETCH_SITE',
    'HTTP_USER_AGENT', 'HTTP_X_FORWARDED_PROTO', 'HTTP_X_REQUESTED_WITH',
])
SAFE_RESPONSE_HEADERS = frozenset(name.lower() for name in [
    'Cache-Control', 'Content-Language', 'Content-Length', 'Content-Type', 'Cross-Origin-Opener-Policy',
    'Expires', 'Referrer-Policy', 'Vary', 'X-Content-Type-Options', 'X-Frame-Options',
])
# Defence in depth: even an allow-listed name is redacted if it looks like it carries a credential.
_SENSITIVE_NAME = re.compile(r'COOKIE|AUTH|TOKEN|CSRF|SECRET|PASSWORD|SESSION|KEY|SIGNATURE', re.IGNORECASE)
REDACTED = '[redacted]'


def log_cond(request):
    return re.search(r'^/(login|logout|auth)', request.path)


def _safe_value(name, value, allowed):
    if name in allowed and not _SENSITIVE_NAME.search(name):
        return value
    return REDACTED


class HeadersLoggingMiddleware(object):
    """DEBUG-only request/response header logging. Never logs credentials, cookies, client IPs or query strings."""

    def process_response(self, request, response):
        keys = sorted(k for k in request.META if k.startswith(('HTTP_', 'CONTENT_')))
        meta = ''.join('%s=%s\n' % (k, _safe_value(k, request.META[k], SAFE_REQUEST_HEADERS)) for k in keys)
        response_headers = [(str(k), _safe_value(str(k).lower(), str(v), SAFE_RESPONSE_HEADERS))
                            for k, v in response.items()]
        response_headers += [('Set-Cookie', REDACTED) for _ in response.cookies.values()]
        headers = ''.join('%s: %s\n' % pair for pair in response_headers)
        # The path without its query string: query strings can carry reset tokens, keys and personal data.
        url = request.build_absolute_uri(request.path)
        req_log.debug('%s %s\n%s\n%s\n%s', request.method, url, meta, response.status_code, headers)
        return response

    def __init__(self, get_response):
        self.get_response = get_response

    def __call__(self, request):
        response = self.get_response(request)
        self.process_response(request, response)
        return response
