import json
import os
from pathlib import Path
import sys
import tempfile
from types import SimpleNamespace
import unittest
from unittest.mock import Mock, patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "tools"))
from relay import access
from relay.announcement import account_info
from relay.ingress import Gateway
from relay.security import store_private
from relay.trial import current_key, trial_key
from relay.watcher import checked_state, synchronizer
from supervise import valid_health


class Station(unittest.TestCase):
    def test_app_cannot_extend_the_trial_by_reconnecting(self):
        gw = Gateway.__new__(Gateway)
        gw.until = 510
        gw.seconds = 360
        gw.first_publish = None
        gw.media_cap = 119
        with patch("relay.ingress.time.monotonic", return_value=152):
            self.assertEqual(gw.remaining(), 119)
            gw.limit_publication()
        self.assertEqual(gw.until, 271)
        with patch("relay.ingress.time.monotonic", return_value=260):
            gw.limit_publication()
            self.assertEqual(gw.remaining(), 11)
        self.assertEqual(gw.until, 271)

    def test_trial_key_is_separate_redacted_and_expires(self):
        with tempfile.TemporaryDirectory() as td:
            root = Path(td).resolve()
            store_private(root / "accepted.json", {"untouched": True})
            key = {"key": "probe-not-a-live-key"}
            self.assertEqual(trial_key(root, "youtube-set", key, clock=lambda: 500), {"youtube": True})
            self.assertNotIn(key["key"], str(trial_key(root, "youtube-status", {}, clock=lambda: 800)))
            with self.assertRaises(ValueError):
                current_key(root)
            self.assertEqual(trial_key(root, "youtube-status", {}, clock=lambda: 22400), {"youtube": False})
            self.assertFalse((root / "test-youtube.json").exists())
            self.assertEqual(json.loads((root / "accepted.json").read_bytes()), {"untouched": True})

    def test_no_credential_in_telemetry(self):
        row = {"name": "RTMP-Basic", "key": "probe-not-a-live-key", "url": "rtmp://in.zap.stream/basic"}
        result = account_info({"endpoints": [row], "balance": 1000})
        self.assertTrue(result["has_credit"] and result["plaintext"] and not result["zap_tls"])
        self.assertNotIn(row["key"], json.dumps(result))
        self.assertFalse(valid_health({"running": False, "route": row}))
        self.assertFalse(valid_health({"video": row["key"]}))
        self.assertTrue(valid_health({"armed": True, "max_seconds": 119, "plaintext_zap": True}))

    def test_scoped_access_only_and_remove_on_failure(self):
        addresses = {"local": "10.4.0.1", "peer": "10.4.0.2", "lan": "192.168.5.9", "shield": "192.168.5.10"}
        with patch.object(access, "wireguard_route"), patch.object(access, "interface", return_value="test0"), \
             patch.object(access, "command", return_value="private"), \
             patch.object(access.subprocess, "run", return_value=SimpleNamespace(returncode=0)):
            rules = list(access.lg1_rules(addresses, access.time.time()+1200))
            self.assertEqual(len(rules), 2)
            for port, (_, add, _) in zip((31935, 31936), rules):
                self.assertIn(f'port="{port}"', add[2])
                self.assertIn('source address="10.4.0.2/32"', add[2])
                self.assertIn('destination address="10.4.0.1/32"', add[2])
                self.assertTrue(add[3].startswith("--timeout="))
                self.assertNotIn("--permanent", add)
            check, add, remove = next(access.home_rules(addresses, access.time.time()+1200))
            for field in ("--datestop", "test0", "31935", "192.168.5.10/32", "192.168.5.9/32"):
                self.assertIn(field, add)
            self.assertNotIn("31936", add)
            self.assertEqual(add[4:], remove[4:])
        with patch.object(access, "command", side_effect=[False, "", True, True, "", False]) as call:
            with self.assertRaisesRegex(RuntimeError, "simulate"):
                with access.own_rule((check, add, remove)):
                    raise RuntimeError("simulate")
            self.assertEqual(call.call_args_list[-2].args[0], remove)
        with patch.object(access, "command", return_value=True) as call:
            with self.assertRaises(RuntimeError), access.own_rule((check, add, remove)):
                self.fail("Existing rule should be untouched")
            self.assertEqual(call.call_count, 1)

    def test_prior_goals_and_rejected_lookups(self):
        first = "https://www.youtube.com/watch?v=test_video1"
        second = "https://www.youtube.com/watch?v=test_video2"
        for bad in (first+"&url=other", "http://localhost/", "file:///a", first + "\n", "https://youtube.com/"):
            with self.assertRaises(ValueError):
                checked_state({"pending_goals": [bad]})
        class Fixture:
            def __init__(self, *args):
                self.state = {"url": first}
            def save_state(self, value):
                self.state = value
            def prepare(self, url):
                raise RuntimeError("interrupted")
        sync = synchronizer(SimpleNamespace(Synchronizer=Fixture), None, None, Path("no-such-state"), None)
        with self.assertRaises(RuntimeError):
            sync.prepare(second)
        self.assertEqual(sync.state, {"url": second, "pending_goals": [first]})
        with self.assertRaises(RuntimeError):
            sync.prepare(first)
        self.assertEqual(sync.state, {"url": first, "pending_goals": [second]})
