"""Regression and isolation tests. No production address is ever contacted."""
import hashlib
import io
import json
import os
from pathlib import Path
import secrets
import socket
import ssl
import sys
import tempfile
import time
from types import SimpleNamespace
import unittest
from unittest.mock import Mock, patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "tools"))
from relay.edge import ready_to_commit
from relay.egress import Bridge, Target, YOUTUBE
from relay.ingress import (ENVELOPE, HEAD, METADATA, OFFER, PREFLIGHT, SCENES, delivery_hint, keyframe,
                           packets, route_flags)
from relay.nginx import nginx_text
from relay.ownership import Ownership
from relay.passage import Passage
from relay.publisher import LOOPBACK, LocalPublisher, media
from relay.routes import Routes, disabled, exclusive, redacted, update, validate
from relay.rtmp import messages, read, send
from relay.security import (Enrollment, PAIR, client_context, credential_hash, generate_identity,
                            load_json, local_address, read_private, store_private)
from relay.status import (IDLE, LIVE, UNKNOWN, DISARMED, REQUEST, Detector, PublisherStatus,
                          publisher_signal, wireguard_route)
from relay.watcher import evaluate
from relay_test import MODULE, Lab, synthetic_client
from shield_relay import clean, relay_identity, wait_for_validity
from device import RunError

ZAP = "rtmps://ingest.zap.stream:443/live"
TEMPORARY = "synthetic-throwaway-key"


class Private(unittest.TestCase):
    def setUp(self):
        work = tempfile.TemporaryDirectory()
        self.addCleanup(work.cleanup)
        self.root = Path(work.name).resolve()

    def wait_until(self, condition, seconds=3):
        until = time.monotonic() + seconds
        while not condition() and time.monotonic() < until:
            time.sleep(.02)
        self.assertTrue(condition())


class Credentials(Private):
    def test_no_credential_storage_outside_owner_only_files(self):
        file = self.root / "publisher.json"
        store_private(file, {"enabled": True})
        self.assertTrue(load_json(file)["enabled"])
        self.assertEqual(file.stat().st_mode & 0o777, 0o600)
        link = self.root / "alias"
        link.symlink_to(file)
        with self.assertRaises(OSError):
            read_private(link)
        file.chmod(0o640)
        with self.assertRaises(ValueError):
            read_private(file)
        store_private(file, b'{"enabled":false, "enabled":true}')
        with self.assertRaises(ValueError):
            load_json(file)
        self.root.chmod(0o750)
        with self.assertRaises(ValueError):
            store_private(file, {})

    def test_one_enrollment_stores_only_a_verifier(self):
        code = "157382"
        token = secrets.token_hex(32).encode("ascii")
        digest = credential_hash(token).encode()
        packet = PAIR + code.encode() + digest
        state = Enrollment(self.root, code)
        self.assertFalse(state.accept(packet + b"\n"))
        self.assertTrue(state.accept(packet))
        self.assertFalse(state.accept(packet))
        self.assertFalse(state.available)
        stored = read_private(self.root / "publisher.json")
        self.assertNotIn(token, stored)
        self.assertEqual(json.loads(stored)["sha256"], digest.decode())
        for bad in (b"x", b"A" * 64, digest[:-1], digest + b"x", b"0" * 64 + b"\n"):
            with self.assertRaises(ValueError):
                credential_hash(bad)

    def test_three_rejections_or_expiration_close_the_window(self):
        e = Enrollment(self.root, "770011")
        for _ in range(3):
            self.assertFalse(e.accept(PAIR + b"770012" + b"a"*64))
        self.assertFalse(e.accept(PAIR + b"770011" + b"a"*64))
        e = Enrollment(self.root, "770011", lifetime=1)
        with patch("relay.security.time.monotonic", return_value=e.until):
            self.assertFalse(e.accept(PAIR + b"770011" + b"a"*64))
        self.assertFalse((self.root / "publisher.json").exists())

    def test_canonical_addresses_and_invite(self):
        for ip in ("0.0.0.0", "8.8.8.8", "localhost", "::1", "127.0.0.2", "10.0.0.01", "192.0.2.8"):
            for lab in (True, False):
                with self.assertRaises(ValueError):
                    local_address(ip, lab=lab)
        with self.assertRaises(ValueError):
            local_address(LOOPBACK, lab=False)
        with self.assertRaises(ValueError):
            Passage(LOOPBACK, LOOPBACK, LOOPBACK, "10.0.0.3", lab=True)
        public = generate_identity(self.root, "10.23.0.44")
        path = self.root / "relay-public.json"
        profile, fp = relay_identity("10.23.0.45", path)
        self.assertEqual(profile["via"], "10.23.0.45")
        self.assertEqual(len(fp), 19)
        with self.assertRaises(ValueError):
            relay_identity(public["address"], path)
        store_private(path, dict(public, extra="unexpected"))
        with self.assertRaises(ValueError):
            relay_identity("10.23.0.45", path)
        with self.assertRaises(ValueError):
            generate_identity(self.root, public["address"])

    def test_wait_for_clock_never_changes_device_time(self):
        identity = generate_identity(self.root, LOOPBACK, lab=True)
        device = Mock()
        device.shell.return_value = str(int(time.time()))
        wait_for_validity(device, identity)
        device.shell.assert_called_once_with("date", "+%s")
        for wrong in (-3600, 100000):
            device.shell.return_value = str(int(time.time() + wrong))
            with self.assertRaises(RunError):
                wait_for_validity(device, identity)

    def test_wireguard_route_refuses_default_fallback(self):
        local, peer = "10.1.2.3", "10.1.2.4"
        iface = {"ifname": "fixture", "flags": ["UP"], "linkinfo": {"info_kind": "wireguard"},
                 "addr_info": [{"local": local}]}
        for target in ("wan", "fixture"):
            with patch("relay.status.subprocess.run", side_effect=[
                    SimpleNamespace(stdout=json.dumps([iface])),
                    SimpleNamespace(stdout=json.dumps([{"dev": target}]))]):
                if target == "wan":
                    with self.assertRaises(ValueError):
                        wireguard_route(local, peer)
                else:
                    wireguard_route(local, peer)

    def test_minted_token_detected_without_storing_it_in_report(self):
        token = secrets.token_hex(32).encode()
        verifier = credential_hash(token)
        self.assertFalse(clean(b"publish " + token, verifier, set()))
        self.assertTrue(clean(b"redacted", verifier, set()))
        self.assertFalse(clean(b"other-sentinel", verifier, {b"sentinel"}))


class RouteTests(Private):
    def test_destination_allowlist_and_no_automatic_plaintext(self):
        for name, endpoint in (("youtube", YOUTUBE), ("zap", ZAP)):
            target = Target(name, endpoint, TEMPORARY)
            self.assertTrue(target.tls)
            self.assertNotIn(TEMPORARY, repr(target))
            self.assertIn("push rtmp://127.0.0.1:", target.push(50000))
            with self.assertRaises(ValueError):
                Bridge(target)
            with self.assertRaises(ValueError):
                Target(name, endpoint, TEMPORARY, lab=True)
        fake = Target("zap", "rtmps://127.0.0.1:40001/g1-laboratory", TEMPORARY, lab=True)
        with self.assertRaises(ValueError):
            Bridge(fake, mock_ca=self.root / "bad", operator_armed=True)
        plain = "rtmp://ingest.zap.stream/live"
        self.assertFalse(Target("zap", plain, TEMPORARY, allow_plaintext_zap=True).tls)
        for endpoint in (plain, ZAP + "?id=x", ZAP + "#abc", ZAP.replace("443", "80"),
                         ZAP.replace("ingest", "foo@ingest"), ZAP.replace("stream", "stream.example"),
                         ZAP.replace("zap.", "notzap."), ZAP + "/..", "rtmps://127.0.0.1:34442/g1-laboratory"):
            with self.assertRaises(ValueError):
                Target("zap", endpoint, TEMPORARY)
        for key in ("", "short", TEMPORARY + ";", TEMPORARY + " ", TEMPORARY + "$value", "x" * 257):
            with self.assertRaises(ValueError):
                Target("youtube", YOUTUBE, key)

    def test_validate_and_preserve_independent_keys(self):
        original = disabled()
        first = update(original, "youtube", enabled=True, replacement=TEMPORARY)
        both = update(first, "zap", enabled=True, endpoint=ZAP, replacement="fixture-other-key")
        self.assertEqual(both["youtube"], first["youtube"])
        self.assertEqual(original, disabled())
        self.assertNotIn(TEMPORARY, json.dumps(redacted(both)))
        saved = update(both, "youtube", enabled=False)
        self.assertEqual(saved["youtube"]["key"], TEMPORARY)
        self.assertEqual(update(saved, "youtube", enabled=True), both)
        self.assertEqual(update(both, "zap", enabled=False, clear=True), first)
        for bad in (dict(both, version=True), dict(both, service={}), dict(both, zap=[]),
                    dict(both, youtube={**first["youtube"], "enabled": "yes"})):
            with self.assertRaises(ValueError):
                validate(bad)
        with self.assertRaises(ValueError):
            update(disabled(), "youtube", enabled=True)
        with self.assertRaises(ValueError):
            update(both, "youtube", enabled=True, clear=True)

    def test_lock_and_atomic_revert(self):
        with exclusive(self.root):
            with self.assertRaises(BlockingIOError), exclusive(self.root):
                self.fail("Concurrent edit acquired operator lock")
        routes = Routes(self.root, self.root / "synthetic.so")
        a = update(disabled(), "youtube", enabled=True, replacement=TEMPORARY)
        b = update(a, "zap", enabled=True, replacement="fixture-other-key", endpoint=ZAP)
        with patch("relay.routes.Instance") as syntax:
            routes.stage(a)
            routes.commit()
            self.assertEqual(routes.current(False), a)
            syntax.side_effect = ValueError("invalid module")
            with self.assertRaises(ValueError):
                routes.stage(b)
            self.assertEqual(routes.current(), a)
            syntax.side_effect = None
            routes.stage(b)
            self.assertEqual(routes.current(False), a)
            self.assertEqual(routes.current(), b)
            routes.discard()
            self.assertEqual(routes.current(), a)
            routes.stage(b)
            routes.commit()
            self.assertEqual(routes.current(), b)
            routes.restore()
            self.assertEqual(routes.current(), a)
            self.assertFalse(routes.candidate.exists())

    def test_distinct_loopback_namespace_and_ownership(self):
        module = self.root / "ngx_rtmp_module.so"
        module.touch()
        target = Target("zap", "rtmps://127.0.0.1:40001/g1-laboratory", TEMPORARY, lab=True)
        body = nginx_text(module, 40002, 40003, [target.push(40004)], auth_port=40005)
        for token in ("application shield-lab", "worker_processes 1;", "wait_key on;", "wait_video on;",
                      "deny play all;", "meta publish;", "push_reconnect 1s;", "access_log off;",
                      "on_publish http://127.0.0.1:40005/publish;"):
            self.assertIn(token, body)
        self.assertNotIn("application local", body)
        self.assertNotIn("1935", body)
        self.assertNotIn("8089", body)
        for push in ("push rtmp://127.0.0.1:40000;foo;", "push rtmp://127.0.0.1:{40000};", "push rtmp://example;"):
            with self.assertRaises(ValueError):
                nginx_text(module, 40002, 40003, [push], auth_port=40005)
        owner = Ownership("shield-lab", "fixture", 40000)
        ticket = owner.issue()
        self.assertFalse(owner.consume("unrelated"))
        self.assertTrue(owner.consume(ticket))
        self.assertFalse(owner.consume(ticket))


class ProtocolTests(Private):
    def test_roundtrip_across_three_byte_rollover(self):
        packets_to_check = [(9, 1, stamp, bytes(range(96)) * 98)
                            for stamp in (0, 0xfffffe, 0xffffff, 0x1000000, 43_200_000)]
        stream = io.BytesIO()
        conn = SimpleNamespace(sendall=stream.write)
        send(conn, 1, (4096).to_bytes(4))
        for kind, _, stamp, data in packets_to_check:
            media(conn, kind, stamp, data)
        stream.seek(0)
        incoming = messages(conn, stream)
        for expected in packets_to_check:
            self.assertEqual(next(incoming), expected)
        with self.assertRaises(EOFError):
            next(incoming)

    def test_require_correct_headers_time_and_idr(self):
        video = b"\x17\0\0\0\0\1\x64\0\x28\xff\xe1\0\2\x67\x00\1\0\2\x68\x00"
        audio = b"\xaf\0\x12\x10"
        iframe = b"\x17\1\0\0\0\0\0\0\2\x65\x05"
        delta = iframe.replace(b"\x17", b"\x27").replace(b"\x65", b"\x41")
        self.assertTrue(keyframe(iframe))
        self.assertFalse(keyframe(delta))
        self.assertFalse(keyframe(iframe[:-1]))
        self.assertFalse(keyframe(iframe + b"\0"))
        valid = [(18, 1, 0, HEAD), (9, 1, 0, video), (8, 1, 0, audio),
                 (8, 1, 0, b"\xaf\x01\x00"), (9, 1, 0, iframe), (9, 1, 34, delta)]
        self.assertEqual(len(list(packets(iter(valid)))), len(valid))
        from relay.rtmp import amf
        for rate in (1500, 2000, 2500, 3000, 4000, 5000, 6800):
            header = ENVELOPE + amf({**METADATA, "videodatarate": rate})
            stream = [(18, 1, 0, header)] + valid[1:]
            self.assertEqual(list(packets(iter(stream)))[0], (18, 0, header))
        for override in ({"videodatarate": 5001}, {"videodatarate": "5000"},
                         {"framerate": 60}, {"extra": True}):
            header = ENVELOPE + amf({**METADATA, **override})
            with self.assertRaises(ValueError):
                list(packets(iter([(18, 1, 0, header)] + valid[1:])))
        changes = [(0, (18, 1, 0, HEAD + b"custom")), (1, (8, 1, 0, video)),
                   (2, (8, 1, 0, b"\xaf\0\xff\xff")), (3, (8, 1, 37, valid[3][-1])),
                   (4, (9, 1, 0, delta)), (4, (9, 1, 10, iframe)),
                   (5, (9, 1, 0, delta)), (5, (9, 1, 0x1_0000_0000, delta)),
                   (5, (9, 2, 34, delta)), (5, (20, 1, 34, b"play"))]
        for index, replacement in changes:
            with self.subTest(change=index), self.assertRaises(ValueError):
                list(packets(iter(valid[:index] + [replacement] + valid[index+1:])))

    def test_signal_requires_both_acknowledged_and_one_publisher(self):
        instance = Mock()
        instance.status.return_value = {"publishers": 0}
        gateway = Mock(last_packet=9)
        gateway.ready.is_set.return_value = False
        bridges = {"youtube": Mock(), "zap": Mock()}
        def state(enabled=True):
            return publisher_signal(instance, gateway, bridges, notes_armed=enabled, clock=lambda: 10)
        self.assertEqual(state(False), DISARMED)
        self.assertEqual(state(), IDLE)
        for b in bridges.values():
            b.health.return_value = dict(recent_send=True, publish_hint=True, connected=True, failures=0, connections=1)
            b.target.tls = True
        self.assertEqual(route_flags(bridges, False), 3)
        self.assertEqual(route_flags(bridges, True), 7)
        self.assertEqual(delivery_hint(None), 0)
        self.assertEqual(delivery_hint(bridges["zap"]), 3)
        instance.status.return_value = {"publishers": 1}
        self.assertEqual(state(), UNKNOWN)
        gateway.ready.is_set.return_value = True
        self.assertEqual(state(), LIVE)
        self.assertTrue(ready_to_commit(bridges))
        gateway.last_packet = 4
        self.assertEqual(state(), UNKNOWN)
        gateway.last_packet = 9
        for key in ("recent_send", "publish_hint"):
            bridges["zap"].health.return_value[key] = False
            self.assertEqual(state(), UNKNOWN)
            self.assertFalse(ready_to_commit(bridges))
            bridges["zap"].health.return_value[key] = True
        instance.status.return_value = {"publishers": 2}
        self.assertEqual(state(), UNKNOWN)
        instance.status.side_effect = TimeoutError
        self.assertEqual(state(), UNKNOWN)
        bridges.pop("youtube")
        self.assertEqual(state(), DISARMED)
        with self.assertRaises(ValueError):
            route_flags(bridges, True)

    def test_no_watcher_side_effects_on_unknown_or_inactive(self):
        detector = Mock()
        watcher = Mock(offline_checks=2, pending_checks={"prior": 2})
        watcher.sync.state = {}
        for signal in (DISARMED, UNKNOWN, b"garbage", b""):
            detector.read.return_value = signal
            self.assertEqual(evaluate(detector, watcher), "unknown")
        detector.read.side_effect = OSError
        self.assertEqual(evaluate(detector, watcher), "unknown")
        self.assertEqual(watcher.offline_checks, 0)
        self.assertEqual(watcher.pending_checks, {})
        detector.read.side_effect = None
        detector.read.return_value = IDLE
        self.assertEqual(evaluate(detector, watcher), "idle")
        watcher.tick.assert_not_called()
        detector.read.return_value = LIVE
        self.assertEqual(evaluate(detector, watcher), "live")
        self.assertTrue(watcher.publishing())
        watcher.sync.state = {"url": "synthetic"}
        detector.read.return_value = IDLE
        self.assertEqual(evaluate(detector, watcher), "offline check")
        self.assertFalse(watcher.publishing())
        self.assertEqual(watcher.tick.call_count, 2)

    def test_status_mutual_tls_and_unknown_never_means_offline(self):
        generate_identity(self.root, LOOPBACK, lab=True)
        generate_identity(self.root, LOOPBACK, lab=True, observer=True)
        signal = Mock(return_value=UNKNOWN)
        with PublisherStatus(self.root, LOOPBACK, LOOPBACK, signal, lab=True) as status:
            client = Detector(self.root, LOOPBACK, LOOPBACK, lab=True, port=status.port)
            ctx = client_context(self.root / "gateway.pem")
            with self.assertRaises((OSError, EOFError)), \
                    socket.create_connection((LOOPBACK, status.port), timeout=2) as wire, \
                    ctx.wrap_socket(wire, server_hostname=LOOPBACK) as conn:
                conn.sendall(REQUEST + bytes(32))
                with conn.makefile("rb") as reader:
                    read(reader, 33)
            signal.assert_not_called()
            for value in (DISARMED, UNKNOWN):
                signal.return_value = value
                with self.assertRaises(ValueError):
                    client.publishing()
            signal.return_value = LIVE
            self.assertTrue(client.publishing())
            signal.return_value = IDLE
            self.assertFalse(client.publishing())


@unittest.skipUnless(MODULE.is_file(), "Prepare the isolated nginx module for integration checks")
class MockDelivery(Private):
    def test_tls_preflight_playback_second_sender_and_wrong_scope(self):
        with Lab(self.root, 40) as lab:
            expected, server = lab.gateway.session, lab.gateway
            self.assertEqual(lab.detector.read(), IDLE)
            def settled():
                self.wait_until(lambda: lab.passage.active is None and
                                (not server._worker or not server._worker.is_alive()))
            ctx = client_context(self.root / "gateway.pem")
            with socket.create_connection((LOOPBACK, lab.passage.port), timeout=2) as wire, \
                    ctx.wrap_socket(wire, server_hostname=LOOPBACK) as tls, tls.makefile("rb") as reader:
                tls.sendall(PREFLIGHT + lab.token.encode("ascii"))
                self.assertEqual(read(reader, len(OFFER)), OFFER)
                self.assertEqual(read(reader, 17), expected)
                self.assertGreater(int.from_bytes(read(reader, 4)), 0)
            settled()
            self.assertEqual(server.preflights, 1)
            self.assertEqual(server.sessions, 0)
            self.assertEqual(lab.instance.status()["publishers"], 0)
            for params in ({"token": secrets.token_hex(32)}, {"command": "play"}, {"app": SCENES[False]},
                           {"app": "unexpected"}, {"trusted": self.root / "observer.pem"}):
                with self.assertRaises((EOFError, OSError)), synthetic_client(lab, **params):
                    self.fail("Unexpected grant")
                settled()
            self.assertEqual(server.accepted, 0)
            with synthetic_client(lab):
                with self.assertRaises((OSError, EOFError)), synthetic_client(lab):
                    self.fail("Competing sender was accepted")
                self.assertEqual(server.accepted, 1)
                self.assertEqual(server.sessions, 0)
                self.assertEqual(lab.detector.read(), IDLE)
            settled()
            self.assertGreaterEqual(server.rejected, 5)
            self.assertGreaterEqual(lab.passage.rejected, 1)
            self.assertEqual(sum(m.sessions for m in lab.mocks), 0)

    def test_nginx_rejects_direct_publication_without_ownership(self):
        with Lab(self.root, 20) as lab:
            with self.assertRaises((OSError, ValueError, EOFError)), \
                    LocalPublisher(lab.instance.ingest, secrets.token_hex(32)):
                self.fail("nginx admitted a non-gateway publisher")
            self.assertEqual(lab.detector.read(), IDLE)
            self.assertEqual(lab.instance.status()["publishers"], 0)
            self.assertFalse(any(m.sessions for m in lab.mocks))
