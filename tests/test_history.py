import struct
import sys
import tempfile
import threading
import time
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "tools"))
from relay.continuity import ENABLE
from relay.egress import total_retrans
from relay.history import COLUMNS, History, WIRE, REPORT, report, recent, valid
from relay.ingress import HEAD
from relay.rtmp import send
from relay.publisher import media
from relay.status import LIVE, IDLE
from relay_test import Lab, CACHE, feed, synthetic_client

VALUES = (5000, 3902, 3901, 1, 44, 6, 3, 0, 2, 201, 234)


class HistoryTest(unittest.TestCase):
    def test_direction_and_reason_are_numeric(self):
        import asyncio
        from unittest.mock import AsyncMock, Mock
        from relay.egress import Bridge
        bridge = SimpleNamespace()
        reader = AsyncMock()
        writer = Mock()
        reader.read.return_value = b""
        asyncio.run(Bridge.pipe(bridge, reader, writer, False))
        self.assertEqual(bridge.last_end, 21)
        reader.read.side_effect = TimeoutError
        with self.assertRaises(TimeoutError):
            asyncio.run(Bridge.pipe(bridge, reader, writer, False))
        self.assertEqual(bridge.last_end, 22)
        reader.read.side_effect = None
        reader.read.return_value = b"data"
        writer.drain = AsyncMock(side_effect=TimeoutError)
        with self.assertRaises(TimeoutError):
            asyncio.run(Bridge.pipe(bridge, reader, writer, True))
        self.assertEqual(bridge.last_end, 13)

    def test_validate_fixed_numeric_payload(self):
        payload = REPORT + WIRE.pack(*VALUES)
        self.assertEqual(report(payload), VALUES)
        for data in (payload[1:], payload + b"x", REPORT + bytes([255])*WIRE.size, b"x"*54):
            with self.assertRaises(ValueError):
                report(data)
        self.assertFalse(valid(["private"] * len(COLUMNS)))
        self.assertFalse(valid([True] * len(COLUMNS)))

    def test_retrans(self):
        class Socket:
            def getsockopt(self, level, field, length):
                return bytes(100) + struct.pack("=I", 22)
        self.assertEqual(total_retrans(SimpleNamespace(get_extra_info=lambda _: Socket())), 22)
        self.assertIsNone(total_retrans(SimpleNamespace(get_extra_info=lambda _: None)))

    def test_history_bounds_permissions_and_peak(self):
        with tempfile.TemporaryDirectory() as folder:
            root = Path(folder)
            g = SimpleNamespace(ready=threading.Event(), continuity=SimpleNamespace(
                holds=2, resumes=1, holding=threading.Event()), watchdogs=1, performance=(0, VALUES))
            h = History(root)
            data = dict(sent_bytes=0, unsent_bytes=12345, retrans=6, connections=3, failures=1,
                        unexpected="secret")
            outputs = dict(youtube=data, zap=data)
            wall = 3600 * 500000
            h.sample(g, outputs, 0, wall)
            self.assertFalse(list(root.iterdir()))
            g.ready.set()
            h.sample(g, outputs, 0, wall)
            data.update(sent_bytes=5000000, unsent_bytes=1)
            h.sample(g, outputs, 10, wall + 10)
            with patch("relay.history.time.time", return_value=wall + 10):
                row, = recent(root)
                parsed = dict(zip(COLUMNS, row))
                self.assertEqual(parsed["youtube_kbps"], 4000)
                self.assertEqual(parsed["zap_peak_unsent"], 12345)
                self.assertEqual(parsed["camera_holds"], 1)
            path, = root.iterdir()
            self.assertEqual(path.stat().st_mode & 0o777, 0o600)
            self.assertNotIn("secret", path.read_text())
            h.sample(g, outputs, 60, wall + 60)
            g.ready.clear()
            h.sample(g, outputs, 61, wall + 61)
            h.sample(g, outputs, 86400, wall + 86400)
            with patch("relay.history.time.time", return_value=wall + 86400):
                self.assertEqual(len(recent(root)), 1)
            h.sample(g, outputs, 86460, wall + 86460)
            self.assertFalse(list(root.iterdir()))

    @unittest.skipUnless(CACHE.is_file(), "Existing private video fixture required")
    def test_stalled_socket_with_audio_and_telemetry_never_reaches_providers(self):
        import av
        with tempfile.TemporaryDirectory() as folder:
            with Lab(folder, 40, grace=12) as lab:
                g = lab.gateway
                with synthetic_client(lab) as conn, av.open(str(CACHE)) as source:
                    send(conn, 20, ENABLE[3], 1)
                    media(conn, 18, 0, HEAD)
                    media(conn, 9, 0, b"\x17\0\0\0\0" + source.streams.video[0].codec_context.extradata)
                    media(conn, 8, 0, b"\xaf\0" + source.streams.audio[0].codec_context.extradata)
                    start = time.monotonic()
                    for packet in source.demux():
                        if not packet.size or packet.pts is None or packet.pts < 0:
                            continue
                        stamp = int(1000 * packet.pts * packet.time_base + .5)
                        if stamp >= 5800 or g.continuity.holding.is_set():
                            break
                        time.sleep(max(0, start + stamp / 1000 - time.monotonic()))
                        if packet.stream.type == "video":
                            if stamp >= 3000:
                                continue
                            media(conn, 9, stamp, bytes([23 if packet.is_keyframe else 39, 1, 0, 0, 0]) + bytes(packet))
                            if stamp == 2000:
                                send(conn, 20, REPORT + WIRE.pack(*VALUES), 1)
                        elif stamp < 4800:
                            media(conn, 8, stamp, b"\xaf\1" + bytes(packet))
                    self.assertEqual(g.performance[1], VALUES)
                    self.assertTrue(g.continuity.holding.is_set())
                    self.assertEqual(g.watchdogs, 1)
                    self.assertLess(time.monotonic() - start, 5.8)
                time.sleep(.5)
                self.assertEqual(lab.detector.read(), LIVE)
                feed(lab, 3, False, continuity=True, stop=True)
                time.sleep(.5)
                self.assertEqual(lab.detector.read(), IDLE)
                self.assertEqual((g.sessions, g.continuity.resumes), (1, 1))
            for m in lab.mocks:
                self.assertFalse(m.errors)
                self.assertEqual(len(m.captures), 1)
                path = m.directory / "wire-0.flv"
                self.assertNotIn(REPORT + WIRE.pack(*VALUES), path.read_bytes())
                with av.open(str(path)) as stream:
                    frames = 0
                    for frame in stream.decode(video=0):
                        self.assertFalse(frame.is_corrupt)
                        frames += 1
                    self.assertEqual(frames, m.captures[0]["video"])
