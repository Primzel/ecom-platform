"""Which hosts the platform admin (public schema) answers on. Deny by default."""
from django.conf import settings
from django.core.exceptions import DisallowedHost
from django.http.request import split_domain_port


def platform_host_allowed(request):
    """True only if the request's host (port stripped, lower-cased) is in PLATFORM_ADMIN_HOSTS. Empty denies."""
    allowed = {str(host).strip().lower() for host in getattr(settings, 'PLATFORM_ADMIN_HOSTS', None) or ()}
    allowed.discard('')
    try:
        host, _port = split_domain_port(request.get_host())
    except DisallowedHost:
        return False
    return bool(host) and host in allowed
