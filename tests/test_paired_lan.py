from pathlib import Path
import json
import sys
import unittest
from unittest.mock import Mock, patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "tools"))
from device import RunError
from lan_rules import SOURCE_PORT, SINK_PORT
from paired_lan import invitation, PairedOpen, proof, authorize
from run_g1 import challenge


class FedoraConnectTests(unittest.TestCase):
    host = "192.168.42.10"
    tv = "192.168.42.20"
    key = "a" * 64
    invite = {"acceptOn": tv, "lanSecret": key}

    def test_direct_private_pair_required(self):
        for route, permitted in (({"prefsrc": self.host}, True),
                                 ({"gateway": "192.168.42.1", "prefsrc": self.host}, False),
                                 ({"prefsrc": self.tv}, False)):
            with patch("paired_lan.subprocess.check_output", return_value=json.dumps([route])):
                if permitted:
                    a, b = invitation(self.host, self.tv), invitation(self.host, self.tv)
                    self.assertEqual(a["acceptOn"], self.tv)
                    self.assertNotEqual(a["lanSecret"], b["lanSecret"])
                else:
                    with self.assertRaises(RunError):
                        invitation(self.host, self.tv)
        for host, peer, port in ((self.host, self.tv, 554), (self.tv, self.tv, SINK_PORT),
                                 ("203.0.113.8", self.tv, SINK_PORT), (self.host, "192.168.42.18", SOURCE_PORT)):
            with self.assertRaises(RunError):
                PairedOpen(host, peer, port, self.invite)
        with self.assertRaises(RunError):
            challenge(None, None, "fedora-connect", temporary_firewall=True)

    def test_invalid_or_truncated_server_message_gets_no_response(self):
        nonce = bytes(range(16))
        for invalid in (b"", bytes(32), proof(self.key, SOURCE_PORT, "shield", nonce),
                        proof(self.key, SINK_PORT, "fedora", nonce)):
            conn = Mock()
            conn.recv.side_effect = [nonce, invalid]
            with self.assertRaises(RunError):
                authorize(conn, SINK_PORT, self.key)
            conn.sendall.assert_not_called()

    def test_only_fresh_control_channel_announcements_connect(self):
        link = PairedOpen(self.host, self.tv, SINK_PORT, self.invite)
        with patch("paired_lan.socket.socket") as factory:
            for event in ({}, {"rtspListening": 1}, {"rtmpListening": True}):
                link.signal(event)
                with self.assertRaises(RunError):
                    link.connect()
            factory.assert_not_called()
            conn = factory.return_value
            nonce = bytes(range(16))
            from_tv = bytes.fromhex("3f4dda65d2cd13b96e53090a3d36722908401f6f08c00e52373cab58d8d9ad46")
            conn.recv.side_effect = [nonce[:5], nonce[5:] + from_tv]
            link.signal({"rtmpListening": 1})
            self.assertIs(link.connect(), conn)
            conn.bind.assert_called_once_with((self.host, 0))
            conn.connect.assert_called_once_with((self.tv, SINK_PORT))
            conn.sendall.assert_called_once_with(
                bytes.fromhex("f8156c0a7d28c48c38f239c946ad9bfcc6a337c3509649918886d551148df7ab"))
            link.signal({"rtmpListening": 1})
            with self.assertRaises(RunError):
                link.connect()
            factory.assert_called_once()
            link.signal({"rtmpListening": 2})
            conn.recv.side_effect = [b""]
            with self.assertRaises(RunError):
                link.connect()
            conn.close.assert_called_once()
