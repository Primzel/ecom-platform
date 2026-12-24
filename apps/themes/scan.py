"""Malware scan of uploaded theme packages with a self-hosted clamd (zINSTREAM, standard library only).

Fails closed: only an exact `stream: OK` reply is clean. Every socket error, timeout, bad address, ERROR reply or
unreadable reply raises ScannerUnavailable. Nothing here logs package contents.
"""
import socket
import struct
from contextlib import contextmanager
from dataclasses import dataclass
from typing import Optional

from django.conf import settings

from .errors import ScannerUnavailable, ScanTooLarge

CHUNK_SIZE = 64 * 1024
MAX_REPLY_BYTES = 4096


@dataclass(frozen=True)
class ScanResult:
    clean: bool
    signature: Optional[str]


def parse_address(address):
    """Return ('tcp', (host, port)) or ('unix', path). Anything else is ScannerUnavailable."""
    if isinstance(address, str):
        if address.startswith('tcp://'):
            host, sep, port = address[len('tcp://'):].rpartition(':')
            if sep and host and port.isascii() and port.isdigit() and 0 < int(port) < 65536:
                return 'tcp', (host, int(port))
        elif address.startswith('unix://'):
            path = address[len('unix://'):]
            if path.startswith('/') and len(path) > 1 and '\0' not in path:
                return 'unix', path
    raise ScannerUnavailable('THEME_CLAMD_ADDRESS must be tcp://host:port or unix:///path.')


@contextmanager
def connect(address, timeout):
    kind, target = parse_address(address)
    sock = socket.socket(socket.AF_INET if kind == 'tcp' else socket.AF_UNIX, socket.SOCK_STREAM)
    try:
        sock.settimeout(timeout)
        if kind == 'tcp':
            sock = _connect_tcp(sock, target, timeout)
        else:
            sock.connect(target)
        yield sock
    finally:
        sock.close()


def _connect_tcp(sock, target, timeout):
    # Resolve first so IPv6-only or multi-address hosts work; the first usable address wins.
    sock.close()
    last = None
    for family, kind, proto, _, sockaddr in socket.getaddrinfo(target[0], target[1], type=socket.SOCK_STREAM):
        candidate = socket.socket(family, kind, proto)
        candidate.settimeout(timeout)
        try:
            candidate.connect(sockaddr)
            return candidate
        except OSError as exc:
            candidate.close()
            last = exc
    raise last or OSError('no address')


def _read_reply(sock):
    reply = b''
    while True:
        piece = sock.recv(1024)
        if not piece:
            raise ScannerUnavailable('The scanner closed the connection without a complete reply.')
        reply += piece
        end = reply.find(b'\0')
        if end != -1:
            if end != len(reply) - 1:
                raise ScannerUnavailable('The scanner sent data after its reply.')
            return reply[:end]
        if len(reply) > MAX_REPLY_BYTES:
            raise ScannerUnavailable('The scanner reply is too long.')


def _parse_reply(reply):
    try:
        text = reply.decode('ascii')
    except UnicodeDecodeError:
        raise ScannerUnavailable('The scanner reply is unreadable.') from None
    if text == 'stream: OK':
        return ScanResult(clean=True, signature=None)
    if text.startswith('stream: ') and text.endswith(' FOUND'):
        signature = text[len('stream: '):-len(' FOUND')]
        if signature and signature == signature.strip() and signature.isprintable():
            return ScanResult(clean=False, signature=signature)
    raise ScannerUnavailable('The scanner gave no usable verdict.')


def scan_bytes(data: bytes) -> ScanResult:
    limit = settings.THEME_CLAMD_STREAM_MAX_BYTES
    if len(data) > limit:
        # Refused before any socket work; clamd's own StreamMaxLength (clamav/clamd.conf) is higher than this limit.
        raise ScanTooLarge(
            'This package or one of its files is too large to scan (limit %d MB).' % (limit // (1024 * 1024)))
    timeout = settings.THEME_CLAMD_TIMEOUT
    try:
        with connect(settings.THEME_CLAMD_ADDRESS, timeout) as sock:
            sock.sendall(b'zINSTREAM\0')
            view = memoryview(data)
            for start in range(0, len(view), CHUNK_SIZE):
                chunk = view[start:start + CHUNK_SIZE]
                sock.sendall(struct.pack('>I', len(chunk)) + chunk)
            sock.sendall(struct.pack('>I', 0))
            reply = _read_reply(sock)
    except ScannerUnavailable:
        raise
    except (OSError, ValueError) as exc:
        raise ScannerUnavailable('The scanner could not be reached (%s).' % type(exc).__name__) from None
    return _parse_reply(reply)


def scan_package(package: bytes, entries: dict) -> ScanResult:
    """Scan the whole archive, then each entry in order; return the first not-clean result."""
    result = scan_bytes(package)
    if not result.clean:
        return result
    for data in entries.values():
        result = scan_bytes(data)
        if not result.clean:
            return result
    return ScanResult(clean=True, signature=None)
