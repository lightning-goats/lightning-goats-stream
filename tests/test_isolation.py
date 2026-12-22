import base64
import hashlib
import json
import os
from pathlib import Path
import socket
import struct
import subprocess
import sys
import tempfile
import unittest
from unittest.mock import Mock, patch
from urllib.parse import quote

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "tools"))
import camera
from canary import variants, contains
from device import Device, PACKAGE, RunError
from fixture import Endpoint, tcp_counters
import lan_rules
import lan_access
from profile_g1 import load, validate


class IsolationTests(unittest.TestCase):
    @unittest.skipUnless(sys.platform.startswith("linux") and hasattr(socket, "TCP_INFO"), "Linux TCP_INFO")
    def test_tcp_counters_are_optional_and_numeric_only(self):
        connection = Mock()
        raw = bytearray(228)
        for offset, number in ((100, 3), (152, 18), (156, 2), (224, 4)):
            struct.pack_into("=I", raw, offset, number)
        connection.getsockopt.return_value = raw
        self.assertEqual(tcp_counters(connection), {"total_retrans": 3, "data_segs_in": 18,
                                                  "data_segs_out": 2, "rcv_ooopack": 4})
        connection.getsockopt.return_value = raw[:128]
        self.assertIsNone(tcp_counters(connection))
        connection.getsockopt.side_effect = OSError
        self.assertIsNone(tcp_counters(connection))

    def setUp(self):
        self.profile = {"host": "192.168.9.6", "port": 554, "user": "fake", "password": "fake-pass?@+",
                        "paths": {x: "/livestream/" + x for x in ("11", "12", "13")}}

    def test_invalid_fields_cannot_turn_into_uris(self):
        self.assertEqual(validate(self.profile), self.profile)
        for key, value in (("host", "127.0.0.1"), ("host", "10.0.0.2:554"), ("host", "example.com"),
                           ("host", "203.0.113.4"), ("port", True), ("port", -1),
                           ("user", "bad:auth"), ("password", "a\nb"), ("password", ""),
                           ("paths", {"12": "rtsp://example.com/live"}), ("key", "unrelated")):
            with self.assertRaises(RunError) as err:
                validate({**self.profile, key: value})
            self.assertNotIn(self.profile["password"], str(err.exception))

    def test_profile_requires_private_regular_file(self):
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory) / "profile"
            path.write_text(json.dumps(self.profile))
            path.chmod(0o600)
            self.assertEqual(load(path), self.profile)
            link = path.with_name("link")
            link.symlink_to(path)
            with self.assertRaises(RunError):
                load(link)
            path.chmod(0o640)
            with self.assertRaises(RunError):
                load(path)

    def test_canary_variants_include_credentials_and_encodings(self):
        sentinel = "g1-fixture:a?!%@~+/ "
        patterns = variants([sentinel])
        for rep in (sentinel.encode(), sentinel.encode("utf-16le"), quote(sentinel, safe="").encode(),
                    base64.b64encode(sentinel.encode()), sentinel.encode().hex().encode()):
            self.assertTrue(contains(b"before/" + rep + b"/after", patterns))
        self.assertFalse(contains(b"controller ready", patterns))

    def test_installed_package_must_match_local_apk(self):
        d = Device.__new__(Device)
        with tempfile.TemporaryDirectory() as root:
            path = Path(root) / "local.apk"
            path.write_bytes(b"test")
            expected = hashlib.sha256(path.read_bytes()).hexdigest()
            valid = "package:/data/app/~~abc-1==/" + PACKAGE + "-Abc_89==/base.apk"
            with patch("device.APK", path), patch.object(d, "shell") as shell:
                shell.side_effect = [valid, expected + "  " + valid[8:]]
                self.assertEqual(d.verified_apk(), expected)
                shell.side_effect = [valid, "0" * 64]
                with self.assertRaises(RunError):
                    d.verified_apk()
                for invalid in (valid + "\nsecond", valid.replace(PACKAGE, "other.app"), valid + " | false"):
                    shell.reset_mock()
                    shell.side_effect = [invalid]
                    with self.assertRaises(RunError):
                        d.verified_apk()
                    shell.assert_called_once_with("pm", "path", PACKAGE)

    def test_canary_is_bound_to_apk(self):
        with tempfile.TemporaryDirectory() as root:
            path = Path(root)
            fake = path / "app.apk"
            fake.write_bytes(b"temporary")
            (path / ".private").mkdir()
            record = {field: True for field in ("positive_detector", "invalid_auth_rejected", "valid_auth_decoded",
                      "app_log_clean", "apk_clean", "diagnostics_clean", "capture_clean")}
            record["apk_sha256"] = hashlib.sha256(fake.read_bytes()).hexdigest()
            with patch.object(camera, "ROOT", path), patch.object(camera, "APK", fake):
                with self.assertRaises(RunError):
                    camera.require_canary()
                (path / ".private/canary.json").write_text(json.dumps(record))
                with self.assertRaises(RunError):
                    camera.require_canary()
                record["nested_adts_decoded"] = True
                (path / ".private/canary.json").write_text(json.dumps(record))
                self.assertEqual(camera.require_canary(), record)
                fake.write_bytes(b"new build")
                with self.assertRaises(RunError):
                    camera.require_canary()

    def test_forbid_wildcard_public_mixed_and_production_ports(self):
        for bind, peer, port in (("0.0.0.0", "10.1.2.3", 21935), ("127.0.0.1", "192.168.2.4", 18554),
                                 ("127.0.0.1", "203.0.113.8", 21935), ("127.0.0.1", "127.0.0.1", 1935),
                                 ("127.0.0.1", "127.0.0.1", 8089), ("127.0.0.1", "127.0.0.1", 554)):
            with self.assertRaises(RunError):
                Endpoint(bind, peer, port)

    def test_listener_rejects_wrong_sender(self):
        with Endpoint("127.0.0.1", "127.0.0.1") as test:
            with socket.create_connection(("127.0.0.1", test.port), 2, ("127.0.0.2", 0)) as conn:
                self.assertEqual(conn.recv(1), b"")
            self.assertEqual(test.rejected, 1)
            self.assertEqual(test.sessions, 0)

    def test_device_selection_refuses_ambiguity_and_unpaired_target(self):
        listing = b"List of devices attached\na device model:SHIELD device:mdarcy\nb device model:SHIELD device:mdarcy\n"
        with patch("device._adb", return_value=listing) as adb:
            for serial in ("", "not-present"):
                with patch.dict(os.environ, ANDROID_SERIAL=serial), self.assertRaises(RunError):
                    Device()
            for call in adb.call_args_list:
                self.assertEqual(call.args, ("devices", "-l"))

    def test_no_unrelated_reverse_entry_is_removed(self):
        device = object.__new__(Device)
        with patch.object(device, "adb", side_effect=[b"", b"local tcp:18554 tcp:33333\n"]) as adb:
            with device.reverse(18554, 12345):
                pass
            self.assertEqual(adb.call_count, 2)
            self.assertEqual(adb.call_args_list[0].args, ("reverse", "--no-rebind", "tcp:18554", "tcp:12345"))


class FirewallTests(unittest.TestCase):
    host = "192.168.42.10"
    peer = "192.168.42.21"

    def test_only_private_specific_pair_and_test_ports(self):
        rule = lan_rules.rule_text(self.host, self.peer, 21935)
        self.assertIn('source address="192.168.42.21/32"', rule)
        self.assertIn('destination address="192.168.42.10/32"', rule)
        self.assertIn('port port="21935" protocol="tcp" accept', rule)
        for host, peer, port in ((self.host, self.peer, 1935), (self.host, "203.0.113.1", 18554),
                                 ("0.0.0.0", self.peer, 18554), (self.host, self.host, 21935)):
            with self.assertRaises(RunError):
                lan_rules.rule_text(host, peer, port)

    def test_scoped_rollback_even_on_interruption(self):
        existing = lan_rules.rule_text(self.host, self.peer, 18554)
        installed = {existing}
        calls = []

        def cmd(*args, query=False):
            calls.append(args)
            operation, data = args[0].split("=", 1)
            if query:
                return data in installed
            self.assertNotEqual(data, existing)
            if operation == "--add-rich-rule":
                self.assertEqual(args[1], "--timeout=730")
                installed.add(data)
            elif operation == "--remove-rich-rule":
                installed.remove(data)
            else:
                self.fail(operation)

        audit = []
        with patch.object(lan_rules, "_check_zone"), patch.object(lan_rules, "_call", side_effect=cmd):
            with self.assertRaises(KeyboardInterrupt):
                with lan_rules.temporary(self.host, self.peer, (18554, 21935), 610, audit):
                    self.assertEqual(len(installed), 2)
                    raise KeyboardInterrupt
        self.assertEqual(installed, {existing})
        self.assertTrue(audit[0]["preexisting"] and audit[1]["removed"])
        self.assertNotIn(self.peer, json.dumps(audit))

    def test_failure_to_add_second_rule_restores_first(self):
        sequence = [False, True, True, False, RunError("denied"), True, True, False]
        audit = []
        with patch.object(lan_rules, "_check_zone"), patch.object(lan_rules, "_call", side_effect=sequence):
            with self.assertRaises(RunError):
                with lan_rules.temporary(self.host, self.peer, (18554, 21935), 50, audit):
                    self.fail("callback must not run")
        self.assertTrue(audit[0]["removed"])

    def test_query_error_is_never_interpreted_as_rule_absence(self):
        with patch("lan_rules.subprocess.run", return_value=subprocess.CompletedProcess([], 1, "", "denied")):
            with self.assertRaises(RunError):
                lan_rules._call("--query-rich-rule=fake", query=True)

    def test_operator_prompt_elevates_only_exact_runtime_commands(self):
        calls = []
        rules = set()
        def mock_command(args):
            calls.append(args)
            self.assertEqual(args[:4], ["/usr/bin/sudo", "--", "/usr/bin/firewall-cmd",
                                       "--zone=FedoraWorkstation"])
            verb, rule = args[4].split("=", 1)
            self.assertIn(rule, [lan_rules.rule_text(self.host, self.peer, port) for port in (18554, 21935)])
            if verb == "--add-rich-rule":
                self.assertEqual(args[5:], ["--timeout=10800"])
                rules.add(rule)
            elif verb == "--remove-rich-rule":
                self.assertEqual(len(args), 5)
                rules.remove(rule)
            else:
                self.fail(verb)
            return subprocess.CompletedProcess(args, 0)

        def present(arg, query):
            self.assertTrue(query)
            return arg.split("=", 1)[1] in rules

        with tempfile.TemporaryDirectory() as d, patch.object(lan_access, "LEASE", Path(d) / "lease"), \
                patch("lan_access.Device"), patch("lan_access.route", return_value=(self.host, self.peer)), \
                patch("lan_access._check_zone"), patch("lan_access.os.geteuid", return_value=1000), \
                patch("lan_access.sys.stdin.isatty", return_value=True), patch("builtins.print"), \
                patch("lan_access._call", side_effect=present), \
                patch("lan_access.subprocess.run", side_effect=mock_command):
            preexisting = lan_rules.rule_text(self.host, self.peer, 18554)
            rules.add(preexisting)
            old_mask = os.umask(0o077)
            try:
                lan_access.manage(False)
                self.assertEqual(len(rules), 2)
                self.assertNotIn(self.peer, lan_access.LEASE.read_text())
                lan_access.manage(True)
            finally:
                os.umask(old_mask)
            self.assertEqual(rules, {preexisting})
            self.assertEqual(len(calls), 2)
            lan_access.LEASE.unlink()
            rules.add(lan_rules.rule_text(self.host, self.peer, 21935))
            old_mask = os.umask(0o077)
            try:
                lan_access.manage(False)
                lan_access.manage(True)
            finally:
                os.umask(old_mask)
            self.assertEqual(len(rules), 2)
            self.assertEqual(len(calls), 2)
