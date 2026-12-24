import base64
from pathlib import Path
import sys
import tempfile
import unittest
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "tools"))
from direct_peer import config
from relay.edge import direct_peer
from relay.ingress import Gateway
from relay.security import store_private


class DirectTest(unittest.TestCase):
    def test_peer_scope(self):
        public = base64.b64encode(bytes(range(32))).decode()
        drops, rule, unit = config("10.1.1.9", "10.1.1.1", public, "wg-test")
        self.assertEqual(len(drops), 5)
        self.assertTrue(all("-s 10.1.1.9/32" in d and d.endswith("-j DROP") for d in drops))
        for test in ("! -i wg0", "! -d 10.1.1.1/32", "! -p tcp", "! --dport 31935", "FORWARD"):
            self.assertIn(test, unit)
        self.assertIn("NoNewPrivileges=yes", unit)
        self.assertIn('source address="10.1.1.9/32"', rule)
        self.assertIn("allowed-ips 10.1.1.9/32", unit)
        self.assertNotIn("31936", rule+unit)
        for invalid in (public+"\n", "", "a"*44):
            with self.assertRaises(ValueError):
                config("10.1.1.9", "10.1.1.1", invalid, "wg-test")

    def test_only_wireguard_source_and_home(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            gateway = Gateway.__new__(Gateway)
            gateway.peer = "10.1.1.2"
            def read():
                return direct_peer(root, "10.1.1.1", gateway.peer)
            self.assertIsNone(read())
            store_private(root / "direct.json", {"client": "10.1.1.9"})
            with patch("relay.edge.wireguard_route", side_effect=ValueError):
                self.assertIsNone(read())
            with patch("relay.edge.wireguard_route") as route:
                gateway.direct = read()
                route.assert_called_once_with("10.1.1.1", "10.1.1.9")
            self.assertTrue(gateway.accepts(gateway.peer))
            self.assertTrue(gateway.accepts("10.1.1.9"))
            self.assertFalse(gateway.accepts("10.1.1.10"))
            gateway.direct = None
            self.assertFalse(gateway.accepts("10.1.1.9"))
            self.assertTrue(gateway.accepts(gateway.peer))

    def test_private_upload_is_authenticated_and_bounded(self):
        import io
        from relay.ingress import authorize, UPLOAD, discard_upload
        from relay.security import credential_hash
        token = b"a" * 64
        out = io.BytesIO()
        out.sendall = out.write
        def check(value):
            return authorize(out, io.BytesIO(UPLOAD + value), False, credential_hash(token), None, None)
        with self.assertRaises(ValueError):
            check(b"b" * 64)
        self.assertIs(check(token), UPLOAD)
        self.assertEqual(out.getvalue(), b"")
        source = io.BytesIO(bytes(4800000) + b"end")
        discard_upload(out, source)
        self.assertEqual(source.read(), b"end")
        self.assertEqual(len(out.getvalue()), 49)
        with self.assertRaises(EOFError):
            discard_upload(out, io.BytesIO(bytes(12500)))
