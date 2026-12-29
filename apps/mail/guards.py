"""Outbound checks for SMTP servers entered in the dashboard.

Store-entered servers must use a mail port, TLS, a well-formed host name and resolve only to public addresses. The
address check runs at every connection (apps.mail.backends), not only on save, and the connection is pinned to the
address that was checked, so a DNS change between check and connect can't redirect it. The platform default gets
the same port, TLS and syntax rules but may point at a private address (public_only=False).

Errors carry a reason code only: never the host, an address or a resolver message.
"""
import ipaddress
import re
import socket

ALLOWED_PORTS = frozenset({25, 465, 587, 2525})
CONNECT_TIMEOUT = 10  # seconds
TLS_MODES = frozenset({'starttls', 'ssl'})
_LABEL = re.compile(r'(?!-)[A-Za-z0-9-]{1,63}(?<!-)')
_NAT64 = ipaddress.ip_network('64:ff9b::/96')


class MailHostRefused(Exception):
    """The mail server fails a check. `reason` is one of port, tls, syntax, unresolvable, private."""

    def __init__(self, reason):
        super().__init__('mail server refused: ' + reason)
        self.reason = reason


def _valid_host(host):
    if not isinstance(host, str) or not host or len(host) > 253:
        return False
    try:
        ipaddress.ip_address(host)
        return True
    except ValueError:
        pass
    labels = host[:-1].split('.') if host.endswith('.') else host.split('.')
    return all(_LABEL.fullmatch(label) for label in labels)


def check_static(host, port, security):
    """Checks that need no DNS. Raises MailHostRefused."""
    if isinstance(port, bool) or port not in ALLOWED_PORTS:
        raise MailHostRefused('port')
    if security not in TLS_MODES:
        raise MailHostRefused('tls')
    if not _valid_host(host):
        raise MailHostRefused('syntax')


def _embedded_ipv4(ip):
    """IPv4 addresses carried inside an IPv6 address (mapped, 6to4, Teredo, NAT64): each must be public too."""
    if ip.version != 6:
        return []
    embedded = []
    if ip.ipv4_mapped:
        embedded.append(ip.ipv4_mapped)
    if ip.sixtofour:
        embedded.append(ip.sixtofour)
    if ip.teredo:
        embedded.extend(ip.teredo)
    if ip in _NAT64:
        embedded.append(ipaddress.IPv4Address(int(ip) & 0xFFFFFFFF))
    return embedded


def _is_public(ip):
    if ip.version == 6 and ip.ipv4_mapped:
        ip = ip.ipv4_mapped
    if not ip.is_global or ip.is_multicast:
        return False
    return all(inner.is_global and not inner.is_multicast for inner in _embedded_ipv4(ip))


def resolve_addresses(host, port, *, public_only):
    """The host's addresses in getaddrinfo order, duplicates removed. With public_only, every address must be public,
    otherwise the host is refused. Raises MailHostRefused."""
    try:
        infos = socket.getaddrinfo(host, port, type=socket.SOCK_STREAM)
    except (socket.gaierror, UnicodeError, OSError):
        raise MailHostRefused('unresolvable') from None
    addresses = list(dict.fromkeys(info[4][0] for info in infos))
    if not addresses:
        raise MailHostRefused('unresolvable')
    if public_only:
        for address in addresses:
            try:
                ip = ipaddress.ip_address(address.split('%')[0])
            except ValueError:
                raise MailHostRefused('private') from None
            if not _is_public(ip):
                raise MailHostRefused('private')
    return addresses
