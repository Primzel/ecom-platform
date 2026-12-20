"""Receives CSP violation reports. Logs the directive, the blocked host and the resolved URL name; nothing else."""
import json
import logging
from urllib.parse import urlsplit

from django.conf import settings
from django.core.cache import cache
from django.db import connection
from django.http import HttpResponse
from django.urls import Resolver404, resolve
from django.utils.crypto import salted_hmac
from django.views.decorators.csrf import csrf_exempt
from django.views.decorators.http import require_POST

logger = logging.getLogger('primzel.integrations')
MAX_REPORT_BYTES = 8 * 1024
LIMIT_PER_MINUTE = 20
DEFAULT_TENANT_LIMIT_PER_MINUTE = 200
KEYWORDS = ('inline', 'eval', 'self', 'data', 'blob')


def _printable(value, limit=200):
    return ''.join(ch for ch in value if ch.isprintable() and not ch.isspace())[:limit] or '-'


def _clean_blocked(value):
    """The bare keyword, or scheme://host. Never a path or query: they can carry secrets."""
    if not isinstance(value, str):
        return '-'
    if value in KEYWORDS:
        return value
    try:
        parts = urlsplit(value)
        host = parts.netloc.rsplit('@', 1)[-1]
    except ValueError:
        return '-'
    if not parts.scheme or not host:
        return '-'
    return _printable('{}://{}'.format(parts.scheme, host))


def _clean_url(value, urlconf=None):
    """The resolved URL name of a page. The path is never logged: it can hold reset tokens or order hashes."""
    if not isinstance(value, str):
        return '-'
    try:
        match = resolve(urlsplit(value).path, urlconf=urlconf)
        return _printable(match.view_name or '-')
    except (Resolver404, ValueError):
        return '-'


def _clean_token(value):
    return ''.join(ch for ch in str(value or '-') if ch.isalnum() or ch in '-_')[:40] or '-'


def client_key(schema, address):
    # Hash the address: the cache key must not hold personal data.
    return 'csp-report:{}:{}'.format(schema, salted_hmac('integrations-csp-report', address).hexdigest())


def tenant_key(schema):
    return 'csp-report-tenant:{}'.format(schema)


def _over_limit(key, limit):
    cache.add(key, 0, 60)
    try:
        count = cache.incr(key)
    except ValueError:  # expired between add and incr
        count = 1
    return count > limit


@csrf_exempt
@require_POST
def csp_report(request):
    schema = connection.schema_name
    # REMOTE_ADDR is the proxy's address behind nginx, so the per-client bucket is coarse there. Trusting
    # X-Forwarded-For is an open deployment decision; the per-tenant cap below bounds the damage either way.
    # Short-circuit: a client already over its own limit must not spend the tenant's budget.
    over = _over_limit(client_key(schema, request.META.get('REMOTE_ADDR', '-')), LIMIT_PER_MINUTE) or _over_limit(
        tenant_key(schema), getattr(settings, 'INTEGRATIONS_CSP_REPORT_TENANT_LIMIT', DEFAULT_TENANT_LIMIT_PER_MINUTE))
    if over:
        return HttpResponse(status=204)  # dropped silently, not logged
    try:
        length = int(request.META.get('CONTENT_LENGTH') or 0)
    except ValueError:
        return HttpResponse(status=400)
    if length < 0:
        return HttpResponse(status=400)
    if length > MAX_REPORT_BYTES:
        return HttpResponse(status=413)
    raw = request.body
    if len(raw) > MAX_REPORT_BYTES:
        return HttpResponse(status=413)
    try:
        body = json.loads(raw.decode('utf-8') or '{}')
        report = body.get('csp-report', {}) if isinstance(body, dict) else None
        if not isinstance(report, dict):
            raise ValueError
    except (UnicodeDecodeError, ValueError):
        return HttpResponse(status=400)
    if not report.get('blocked-uri') and not report.get('violated-directive'):
        return HttpResponse(status=204)
    logger.info('csp_violation directive=%s blocked=%s document=%s schema=%s',
                _clean_token(report.get('effective-directive') or report.get('violated-directive')),
                _clean_blocked(report.get('blocked-uri')),
                _clean_url(report.get('document-uri'), getattr(request, 'urlconf', None)), schema)
    return HttpResponse(status=204)
