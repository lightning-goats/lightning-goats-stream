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
