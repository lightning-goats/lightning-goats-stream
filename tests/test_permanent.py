"""Permanent operator controls with disposable keys and no hosts."""
import io
from pathlib import Path
import sys
import tempfile
import time
import unittest
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "tools"))
from relay import station_service as service
from relay.home_job import credential_name, provision, valid_event
from relay.install_station import unit
from relay.security import load_json, store_private, exclusive
from relay.routes import Routes
from relay.handoff import HEADER, OK
from relay.status import REQUEST
from relay_test import MODULE


class Permanent(unittest.TestCase):
    def setUp(self):
        work = tempfile.TemporaryDirectory()
        self.addCleanup(work.cleanup)
        self.root = Path(work.name).resolve()
        self.runtime = self.root / "runtime"
        self.runtime.mkdir(mode=0o700)
        self.enterContext(patch.object(service,"RUNTIME",self.runtime))
        self.enterContext(patch.object(service,"MODULE",MODULE))

    def operate(self, name, **data):
        return service.operate(self.root, name, data)

    def test_client_is_a_local_reference(self):
        for bad in ("", ".", "foo/credential", "foo:bar", "x..y", "name\nnew", "bunker://client"):
            with self.assertRaises(ValueError):
                credential_name(bad)
        provision(self.root, "example-encrypted-client")
        with self.assertRaises(ValueError):
            provision(self.root, "replacement")
        for job in ("passage","relay","announcer"):
            data = unit(self.root, self.root/"stage", job, "operator")
            self.assertEqual("LoadCredentialEncrypted=" in data, job=="announcer")
            self.assertIn("NoNewPrivileges=yes",data)
            self.assertIn("User=operator", data)
            self.assertNotIn(" --notes", data)
        self.assertFalse(valid_event({"step":"client_verified","key":"confidential"}))
        self.assertTrue(valid_event({"step":"monitor","signal":"idle","notes":False}))

    def test_both_routes_are_pending_until_accepted(self):
        self.operate("youtube-save", key="placeholder-youtube-key")
        with self.assertRaises(ValueError):
            self.operate("arm", minutes=60)
        handler = service.route_handler(self.root)
        message = b'{"endpoint":"rtmp://example.zap.stream/basic","key":"placeholder-remote-key"}'
        packet = HEADER + len(message).to_bytes(2,"big") + message
        responses = []
        class Channel:
            sendall = responses.append
        handler(packet[:len(REQUEST)], io.BytesIO(packet[len(REQUEST):]), Channel())
        self.assertEqual(responses, [OK])
        current = self.operate("station-status")
        self.assertTrue(current["youtube"] and current["zap"] and current["plaintext_zap"])
        self.assertTrue(current["pending"])
        self.assertNotIn("placeholder", str(current))
        self.assertFalse((self.root/"accepted.json").exists())
        with self.assertRaises(FileNotFoundError):
            self.operate("arm", minutes=60)
        store_private(self.root/"publisher.json", {"version":1,"sha256":"a"*64,"paired_at":1})
        for bad in (0,1,721,False,"5"):
            with self.assertRaises(ValueError):
                self.operate("arm",minutes=bad)
        self.operate("arm",minutes=60)
        deadline = load_json(self.runtime/"window.json")["end"]
        self.assertAlmostEqual(deadline - time.monotonic(),3600,delta=2)
        with self.assertRaises(ValueError):
            self.operate("youtube-save", key="different-placeholder")
        with exclusive(self.root):
            self.assertEqual(self.operate("disarm"), {"requested":False})
        self.assertFalse(self.operate("station-status")["requested"])

    def test_stale_monitor_and_counterfeit_route(self):
        store_private(self.root/"monitor.json", {"observed_at":0,"signal":"unknown","goal":False,
                                                "notes":False,"synced":False,"category":"ValueError"})
        state = service.monitor_status(self.root)
        self.assertFalse(state["fresh"] or state["authoritative"])
        self.assertTrue(state["error"])
        service.route_handler(self.root)(b"x"*len(REQUEST),io.BytesIO(),None)
        self.assertFalse(Routes(self.root, MODULE).candidate.exists())
