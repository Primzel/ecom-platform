"""Receives CSP violation reports. Logs the directive and URLs without query strings; nothing else."""
import hashlib
import json
import logging
from urllib.parse import urlsplit

from django.core.cache import cache
from django.db import connection
from django.http import HttpResponse
from django.views.decorators.csrf import csrf_exempt
from django.views.decorators.http import require_POST

logger = logging.getLogger('primzel.integrations')
MAX_REPORT_BYTES = 8 * 1024
LIMIT_PER_MINUTE = 20


def _clean_url(value):
    if not isinstance(value, str):
        return '-'
    if value in ('inline', 'eval', 'self', 'data', 'blob'):
        return value
    parts = urlsplit(value)
    cleaned = '{}://{}{}'.format(parts.scheme, parts.netloc.rsplit('@', 1)[-1], parts.path) if parts.scheme else '-'
    return ''.join(ch for ch in cleaned if ch.isprintable() and not ch.isspace())[:200]


def _clean_token(value):
    return ''.join(ch for ch in str(value or '-') if ch.isalnum() or ch in '-_')[:40] or '-'


@csrf_exempt
@require_POST
def csp_report(request):
    # Hash the address: the cache key must not hold personal data.
    client = hashlib.sha256(request.META.get('REMOTE_ADDR', '-').encode()).hexdigest()[:32]
    key = 'csp-report:{}:{}'.format(connection.schema_name, client)
    cache.add(key, 0, 60)
    try:
        count = cache.incr(key)
    except ValueError:  # expired between add and incr
        count = 1
    if count > LIMIT_PER_MINUTE:
        return HttpResponse(status=429)
    try:
        length = int(request.META.get('CONTENT_LENGTH') or 0)
    except ValueError:
        length = MAX_REPORT_BYTES + 1
    if length > MAX_REPORT_BYTES:
        return HttpResponse(status=413)
    try:
        body = json.loads(request.body.decode('utf-8') or '{}')
        report = body.get('csp-report', {}) if isinstance(body, dict) else None
        if not isinstance(report, dict):
            raise ValueError
    except (UnicodeDecodeError, ValueError):
        return HttpResponse(status=400)
    logger.info('csp_violation directive=%s blocked=%s document=%s schema=%s',
                _clean_token(report.get('effective-directive') or report.get('violated-directive')),
                _clean_url(report.get('blocked-uri')), _clean_url(report.get('document-uri')),
                connection.schema_name)
    return HttpResponse(status=204)
