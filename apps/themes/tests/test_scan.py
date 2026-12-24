import socket
import struct
import threading
import time
from dataclasses import FrozenInstanceError
from unittest import SkipTest, TestCase, mock

from django.conf import settings
from django.core.exceptions import ImproperlyConfigured
from django.test import override_settings

from apps.themes import scan
from apps.themes.errors import ScannerUnavailable, ScanTooLarge, ThemeError
from apps.themes.scan import ScanResult, scan_bytes, scan_package


class FakeClamd:
    """A one-connection-at-a-time clamd stand-in on 127.0.0.1. `behaviour(conn, received)` writes the reply."""

    def __init__(self, behaviour, read_all=True):
        self.behaviour = behaviour
        self.read_all = read_all
        self.received = []
        self.sock = socket.socket()
        self.sock.bind(('127.0.0.1', 0))
        self.sock.listen(5)
        self.port = self.sock.getsockname()[1]
        self.thread = threading.Thread(target=self.serve, daemon=True)
        self.thread.start()

    @property
    def address(self):
        return 'tcp://127.0.0.1:%d' % self.port

    def serve(self):
        while True:
            try:
                conn, _ = self.sock.accept()
            except OSError:
                return
            with conn:
                try:
                    if self.read_all:
                        self.received.append(read_instream(conn))
                    self.behaviour(conn)
                except OSError:
                    pass

    def close(self):
        self.sock.close()


def recv_exact(conn, count):
    data = b''
    while len(data) < count:
        piece = conn.recv(count - len(data))
        if not piece:
            raise OSError('closed')
        data += piece
    return data


def read_instream(conn):
    command = recv_exact(conn, len(b'zINSTREAM\0'))
    chunks = []
    while True:
        (size,) = struct.unpack('>I', recv_exact(conn, 4))
        if size == 0:
            break
        chunks.append(recv_exact(conn, size))
    return command, chunks


def replying(reply):
    return lambda conn: conn.sendall(reply)


class ScanBytesTests(TestCase):
    def serve(self, behaviour):
        server = FakeClamd(behaviour)
        self.addCleanup(server.close)
        return server

    def scan_with(self, server, data=b'acme-test-data'):
        with override_settings(THEME_CLAMD_ADDRESS=server.address, THEME_CLAMD_TIMEOUT=2):
            return scan_bytes(data)

    def test_ok_reply_is_clean(self):
        server = self.serve(replying(b'stream: OK\0'))
        result = self.scan_with(server)
        self.assertEqual(result, ScanResult(clean=True, signature=None))

    def test_found_reply_is_not_clean_and_names_the_signature(self):
        server = self.serve(replying(b'stream: Acme-Test-Signature FOUND\0'))
        result = self.scan_with(server)
        self.assertFalse(result.clean)
        self.assertEqual(result.signature, 'Acme-Test-Signature')

    def test_protocol_framing(self):
        server = self.serve(replying(b'stream: OK\0'))
        data = b'x' * (scan.CHUNK_SIZE * 2 + 5)
        self.scan_with(server, data)
        command, chunks = server.received[0]
        self.assertEqual(command, b'zINSTREAM\0')
        self.assertEqual([len(c) for c in chunks], [scan.CHUNK_SIZE, scan.CHUNK_SIZE, 5])
        self.assertEqual(b''.join(chunks), data)

    def test_empty_data_sends_only_the_terminator(self):
        server = self.serve(replying(b'stream: OK\0'))
        self.assertTrue(self.scan_with(server, b'').clean)
        self.assertEqual(server.received[0][1], [])

    def test_error_reply_is_unavailable(self):
        server = self.serve(replying(b'INSTREAM size limit exceeded. ERROR\0'))
        with self.assertRaises(ScannerUnavailable):
            self.scan_with(server)

    def test_unparseable_replies_are_unavailable(self):
        for reply in (b'', b'garbage\0', b'stream: ok\0', b'stream: OK extra\0', b'stream:  FOUND\0',
                      b'stream: FOUND\0', b'stream: OK', b'stream: Sig ERROR\0', b'stream: OK\n\0'):
            with self.subTest(reply=reply):
                server = self.serve(replying(reply))
                with self.assertRaises(ScannerUnavailable):
                    self.scan_with(server)

    def test_unavailable_is_a_theme_error(self):
        self.assertTrue(issubclass(ScannerUnavailable, ThemeError))

    def test_connection_refused_is_unavailable(self):
        probe = socket.socket()
        probe.bind(('127.0.0.1', 0))
        port = probe.getsockname()[1]
        probe.close()
        with override_settings(THEME_CLAMD_ADDRESS='tcp://127.0.0.1:%d' % port, THEME_CLAMD_TIMEOUT=2):
            with self.assertRaises(ScannerUnavailable):
                scan_bytes(b'acme-test-data')

    def test_timeout_is_unavailable(self):
        release = threading.Event()
        self.addCleanup(release.set)
        server = self.serve(lambda conn: release.wait(5))
        started = time.monotonic()
        with override_settings(THEME_CLAMD_ADDRESS=server.address, THEME_CLAMD_TIMEOUT=1):
            with self.assertRaises(ScannerUnavailable):
                scan_bytes(b'acme-test-data')
        self.assertLess(time.monotonic() - started, 4)

    def test_server_closing_early_is_unavailable(self):
        server = self.serve(lambda conn: None)
        with self.assertRaises(ScannerUnavailable):
            self.scan_with(server)

    def test_hostile_server_streaming_without_terminator_is_cut_off(self):
        sent = []

        def flood(conn):
            for _ in range(64):
                conn.sendall(b'A' * 1024)
                sent.append(1)

        server = self.serve(flood)
        with self.assertRaises(ScannerUnavailable):
            self.scan_with(server)

    def test_bad_addresses_are_unavailable(self):
        for address in ('', 'http://clamd:3310', 'tcp://clamd', 'tcp://:3310', 'tcp://clamd:abc', 'tcp://clamd:0',
                        'tcp://clamd:70000', 'unix://relative/path', 'unix://', 'clamd:3310'):
            with self.subTest(address=address):
                with override_settings(THEME_CLAMD_ADDRESS=address):
                    with self.assertRaises(ScannerUnavailable):
                        scan_bytes(b'acme-test-data')

    def test_unix_address_is_used(self):
        import os
        import tempfile
        folder = tempfile.mkdtemp(prefix='acme-test-')
        path = os.path.join(folder, 'clamd.sock')
        listener = socket.socket(socket.AF_UNIX)
        listener.bind(path)
        listener.listen(1)

        def serve():
            conn, _ = listener.accept()
            with conn:
                read_instream(conn)
                conn.sendall(b'stream: OK\0')

        threading.Thread(target=serve, daemon=True).start()
        self.addCleanup(lambda: (listener.close(), os.unlink(path), os.rmdir(folder)))
        with override_settings(THEME_CLAMD_ADDRESS='unix://' + path, THEME_CLAMD_TIMEOUT=2):
            self.assertTrue(scan_bytes(b'acme-test-data').clean)

    def test_non_ascii_reply_is_unavailable(self):
        server = self.serve(replying('stream: Acme-Tést FOUND\0'.encode('utf-8')))
        with self.assertRaises(ScannerUnavailable):
            self.scan_with(server)

    def test_multiple_nul_replies_are_unavailable(self):
        server = self.serve(replying(b'stream: OK\0stream: OK\0'))
        with self.assertRaises(ScannerUnavailable):
            self.scan_with(server)

    def test_clamd_closing_mid_send_is_unavailable(self):
        def close_now(conn):
            conn.shutdown(socket.SHUT_RDWR)

        server = FakeClamd(close_now, read_all=False)
        self.addCleanup(server.close)
        with self.assertRaises(ScannerUnavailable):
            self.scan_with(server, b'x' * (8 * 1024 * 1024))

    def test_over_the_limit_is_refused_without_connecting(self):
        server = self.serve(replying(b'stream: OK\0'))
        with override_settings(THEME_CLAMD_ADDRESS=server.address, THEME_CLAMD_TIMEOUT=2,
                               THEME_CLAMD_STREAM_MAX_BYTES=10):
            with mock.patch.object(scan, 'connect') as connect:
                with self.assertRaises(ScanTooLarge) as caught:
                    scan_bytes(b'x' * 11)
        connect.assert_not_called()
        self.assertEqual(server.received, [])
        self.assertIn('too large to scan', str(caught.exception))
        self.assertTrue(issubclass(ScanTooLarge, ThemeError))

    def test_exactly_at_the_limit_is_streamed(self):
        server = self.serve(replying(b'stream: OK\0'))
        with override_settings(THEME_CLAMD_ADDRESS=server.address, THEME_CLAMD_TIMEOUT=2,
                               THEME_CLAMD_STREAM_MAX_BYTES=10):
            self.assertTrue(scan_bytes(b'x' * 10).clean)
        self.assertEqual(b''.join(server.received[0][1]), b'x' * 10)

    def test_scan_result_is_frozen(self):
        result = ScanResult(clean=True, signature=None)
        with self.assertRaises(FrozenInstanceError):
            result.clean = False

    def test_unavailable_message_carries_a_fixed_reason(self):
        probe = socket.socket()
        probe.bind(('127.0.0.1', 0))
        port = probe.getsockname()[1]
        probe.close()
        with override_settings(THEME_CLAMD_ADDRESS='tcp://127.0.0.1:%d' % port, THEME_CLAMD_TIMEOUT=2):
            with self.assertRaises(ScannerUnavailable) as caught:
                scan_bytes(b'acme-test-data')
        self.assertIn('ConnectionRefusedError', str(caught.exception))

    def test_server_reply_text_is_not_echoed_in_the_error(self):
        server = self.serve(replying(b'Acme-Secret-Reply ERROR\0'))
        with self.assertRaises(ScannerUnavailable) as caught:
            self.scan_with(server)
        self.assertNotIn('Acme-Secret-Reply', str(caught.exception))


class TimeoutSettingTests(TestCase):
    def read(self, value):
        from e_store_primzel.settings.themes import positive_seconds
        with mock.patch.dict('os.environ', {'THEME_CLAMD_TIMEOUT': value}):
            return positive_seconds('THEME_CLAMD_TIMEOUT', '30')

    def test_accepts_ints_and_floats(self):
        self.assertEqual(self.read('30'), 30.0)
        self.assertEqual(self.read('0.5'), 0.5)

    def test_rejects_everything_else(self):
        for value in ('0', '-1', 'abc', '', 'nan', 'inf'):
            with self.subTest(value=value):
                with self.assertRaises(ImproperlyConfigured):
                    self.read(value)


class ScanPackageTests(TestCase):
    def run_scan(self, package, entries, hit_on=None):
        calls = []

        def fake(data):
            calls.append(data)
            if data == hit_on:
                return ScanResult(clean=False, signature='Acme-Test-Signature')
            return ScanResult(clean=True, signature=None)

        with mock.patch.object(scan, 'scan_bytes', fake):
            return calls, scan_package(package, entries)

    def test_clean_package_scans_zip_then_every_entry(self):
        calls, result = self.run_scan(b'zip', {'a.html': b'a', 'b.html': b'b'})
        self.assertTrue(result.clean)
        self.assertEqual(calls, [b'zip', b'a', b'b'])

    def test_stops_at_first_hit_in_the_zip(self):
        calls, result = self.run_scan(b'zip', {'a.html': b'a'}, hit_on=b'zip')
        self.assertFalse(result.clean)
        self.assertEqual(calls, [b'zip'])

    def test_stops_at_first_hit_in_an_entry(self):
        calls, result = self.run_scan(b'zip', {'a.html': b'a', 'b.html': b'b', 'c.html': b'c'}, hit_on=b'b')
        self.assertEqual(result, ScanResult(clean=False, signature='Acme-Test-Signature'))
        self.assertEqual(calls, [b'zip', b'a', b'b'])

    def test_scanner_unavailable_propagates(self):
        with mock.patch.object(scan, 'scan_bytes', side_effect=ScannerUnavailable('down')):
            with self.assertRaises(ScannerUnavailable):
                scan_package(b'zip', {'a.html': b'a'})

    def test_too_large_propagates(self):
        with mock.patch.object(scan, 'scan_bytes', side_effect=ScanTooLarge('big')):
            with self.assertRaises(ScanTooLarge):
                scan_package(b'zip', {'a.html': b'a'})


def clamd_reachable():
    try:
        with scan.connect(settings.THEME_CLAMD_ADDRESS, 0.5):
            return True
    except (ScannerUnavailable, OSError):
        return False


class ClamdIntegrationTests(TestCase):
    @classmethod
    def setUpClass(cls):
        # Probed here, not at import, so collecting the tests never does a DNS lookup.
        if not clamd_reachable():
            raise SkipTest('no clamd reachable at THEME_CLAMD_ADDRESS')
        super().setUpClass()

    def test_eicar_is_detected(self):
        # Built from parts so this source file does not itself contain the signature.
        eicar = (b'X5O!P%@AP[4\\PZX54(P^)7CC)7}$' + b'EICAR-STANDARD-ANTIVIRUS-TEST-FILE' + b'!$H+H*')
        result = scan_bytes(eicar)
        self.assertFalse(result.clean)
        self.assertTrue(result.signature)

    def test_clean_data_is_clean(self):
        self.assertTrue(scan_bytes(b'acme-test-clean-data').clean)
