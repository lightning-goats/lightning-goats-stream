import os
from pathlib import Path
import socket
import sys
import unittest
from unittest.mock import Mock, patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "tools"))
from relay.passage import media_congestion


class MediaCongestion(unittest.TestCase):
    def test_disabled_without_opt_in(self):
        for value in ("", "0", "yes"):
            with patch.dict(os.environ, LG_MEDIA_BBR=value):
                writer = Mock()
                self.assertFalse(media_congestion(writer))
                writer.get_extra_info.assert_not_called()

    @patch.dict(os.environ, LG_MEDIA_BBR="1")
    def test_only_one_socket(self):
        writer = Mock()
        sock = writer.get_extra_info.return_value
        sock.getsockopt.return_value = b"bbr\0"
        self.assertTrue(media_congestion(writer))
        writer.get_extra_info.assert_called_once_with("socket")
        sock.setsockopt.assert_called_once_with(socket.IPPROTO_TCP, socket.TCP_CONGESTION, b"bbr")

    @patch.dict(os.environ, LG_MEDIA_BBR="1")
    def test_fallback(self):
        writer = Mock()
        for exc in (PermissionError(), OSError()):
            writer.get_extra_info.return_value.setsockopt.side_effect = exc
            self.assertFalse(media_congestion(writer))
        writer.get_extra_info.return_value = None
        self.assertFalse(media_congestion(writer))


class NetworkSnapshot(unittest.TestCase):
    def test_only_owner_and_known_ports_are_reported(self):
        from media_network import REMOTE
        namespace = {}
        exec(REMOTE, namespace)
        metrics = namespace["metrics"]
        sample = ('ESTAB 0 123 10.0.0.1:54321 1.1.1.1:443 users:(("python",pid=72,fd=3)) '
                  'bbr rtt:42.2/3.2 cwnd:66 bytes_retrans:1234 notsent:4')
        self.assertIsNone(metrics(sample, 7, False, True))
        self.assertIsNone(metrics(sample, 72, True, True))
        self.assertIsNone(metrics(sample.replace(':443 ', ':8080 '), 72, False, True))
        self.assertIsNone(metrics(sample.replace('1.1.1.1','127.0.0.1'),72,False,True))
        self.assertEqual(metrics(sample,72,False,True),
                         dict(path='youtube', recv_q=0, send_q=123, cc='bbr', rtt=42.2,
                              cwnd=66, bytes_retrans=1234, notsent=4))
        self.assertEqual(metrics(sample,72,False,False)['path'], 'tls')
        self.assertEqual(metrics(sample.replace(':443 ',':1935 '),72,False,True)['path'], 'zap')


class ProviderQueues(unittest.IsolatedAsyncioTestCase):
    def test_sustained_pressure_and_hysteresis(self):
        from relay.egress import Backlog
        monitor = Backlog()
        trace = [(0, 1), (300000, 2), (300000, 2), (100000, 2),
                 (300000, 2), (300000, 2), (300000, 2), (300000, 2),
                 (300000, 3), (110000, 3), (65536, 1), (None, 0)]
        for index, (size, expected) in enumerate(trace):
            self.assertEqual(monitor.sample(size, index / 4), expected)

    def test_legacy_receipt_layout(self):
        from relay.ingress import send_receipt
        conn = Mock()
        for y in range(4):
            for z in range(4):
                bridges = {"youtube": Mock(), "zap": Mock()}
                for b, level in zip(bridges.values(), (y, z)):
                    b.health.return_value = dict(queue_level=level, recent_send=True, publish_hint=True)
                send_receipt(conn, bridges)
                raw = conn.sendall.call_args.args[0]
                self.assertEqual(raw, b"\x03LG" + bytes([y * 4 + z]) +
                                 b"\x00\x00\x04\x04\x00\x00\x00\x00LG\x03\x03")

    async def test_stuck_close_aborts_and_normal_close_does_not(self):
        import asyncio
        from relay.egress import close_stream
        from unittest.mock import AsyncMock
        writer = Mock()
        writer.wait_closed = AsyncMock()
        await close_stream(writer)
        writer.transport.abort.assert_not_called()
        writer.wait_closed = asyncio.Event().wait
        await asyncio.wait_for(close_stream(writer), 2)
        writer.transport.abort.assert_called_once()

    async def test_timeout_and_unsent_bytes_on_blocked_loopback(self):
        import asyncio
        from relay.egress import bound_provider_socket, unsent_bytes, close_stream
        with socket.socket() as server:
            server.setsockopt(socket.SOL_SOCKET, socket.SO_RCVBUF, 4096)
            server.bind(("127.0.0.1", 0))
            server.listen()
            server.setblocking(False)
            _, writer = await asyncio.open_connection(*server.getsockname())
            peer, _ = await asyncio.get_running_loop().sock_accept(server)
            with peer:
                try:
                    self.assertTrue(bound_provider_socket(writer))
                    sock = writer.get_extra_info("socket")
                    self.assertEqual(sock.getsockopt(socket.IPPROTO_TCP, socket.TCP_USER_TIMEOUT), 15000)
                    self.assertEqual(unsent_bytes(writer), 0)
                    sock.setsockopt(socket.SOL_SOCKET, socket.SO_SNDBUF, 65536)
                    writer.write(bytes(1024 * 1024))
                    await asyncio.sleep(.05)
                    self.assertGreater(unsent_bytes(writer), 262144)
                finally:
                    await close_stream(writer)
                self.assertTrue(writer.is_closing())
