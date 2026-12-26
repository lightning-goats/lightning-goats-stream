"""Local mock providers only. Exercise the real passage, TLS, nginx and both pushes."""
from pathlib import Path
import sys
import tempfile
import time
import unittest

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "tools"))
from relay.continuity import CAPABILITY, parameters, slate_frames
from relay.ingress import keyframe
from relay.status import LIVE, IDLE
from relay_test import CACHE, Lab, feed, synthetic_client
from wire import read_arrivals


class ContinuityTest(unittest.TestCase):
    def test_slate_keeps_latest_parameters_across_bitrate_restarts(self):
        from relay.continuity import updated_parameters
        pair = bytes.fromhex("00000002674d000000026805")
        head = bytes.fromhex("1701000000")
        self.assertEqual(updated_parameters(head + pair + bytes.fromhex("0000000165"), b"old"), pair)
        self.assertEqual(updated_parameters(head + pair[:-1], b"old"), b"old")

    @unittest.skipUnless(CACHE.is_file(), "Requires the existing synthetic fixture")
    def test_early_slate_stops_without_waiting_for_an_idr(self):
        from unittest.mock import patch
        import relay_test
        from relay.continuity import END
        from relay.rtmp import send
        transport = relay_test.media
        with tempfile.TemporaryDirectory() as folder:
            with Lab(folder, 20, grace=10) as lab:
                g = lab.gateway
                def stop(conn, kind, stamp, payload):
                    if stamp >= 1800:
                        self.assertTrue(g.continuity.holding.wait(2))
                        send(conn, 20, END[3], 1)
                        time.sleep(.4)
                        raise InterruptedError
                    transport(conn, kind, stamp, payload)
                with patch.object(relay_test, "media", stop), self.assertRaises(InterruptedError):
                    feed(lab, 4, False, resilient=True, owner=bytes(range(16)))
                self.assertFalse(g.ready.is_set())
                self.assertFalse(g.continuity.holding.is_set())
                self.assertEqual((g.last_end, g.failures), (1, 0))

    def test_slate_starts_with_idr(self):
        frames = slate_frames()
        self.assertEqual(len(frames), 30)
        self.assertTrue(keyframe(frames[0]))
        self.assertFalse(any(map(keyframe, frames[1:])))
        self.assertEqual(CAPABILITY, b"LG-SLATE-60/1")

    def test_parameter_bounds(self):
        for invalid in (bytes(16), bytes(10) + b"\xe1\xff\xff" + bytes(4),
                        bytes(10) + b"\xe1\0\1\x67\1\0\1\x65"):
            with self.assertRaises(ValueError):
                parameters(invalid)

    @unittest.skipUnless(CACHE.is_file(), "Requires the existing synthetic fixture")
    def test_same_socket_backlog_then_watchdog_and_scoped_return(self):
        import av
        import relay_test
        from unittest.mock import patch
        owner = bytes(range(16))
        transport = relay_test.media
        with tempfile.TemporaryDirectory() as folder:
            with Lab(folder, 45, grace=12) as lab:
                g = lab.gateway
                c = g.continuity
                delayed = False

                def stall(conn, kind, stamp, payload):
                    nonlocal delayed
                    if stamp >= 6100:
                        self.assertTrue(c.holding.wait(2))
                        time.sleep(3.6)
                        raise InterruptedError
                    if not delayed and stamp >= 1850:
                        delayed = True
                        # The queued two-second IDR is stale. Resume at four.
                        time.sleep(1.6)
                        self.assertTrue(c.holding.is_set())
                    if 3500 < stamp < 3900:
                        self.assertTrue(c.holding.is_set())
                    transport(conn, kind, stamp, payload)

                with patch.object(relay_test, "media", stall), self.assertRaises(InterruptedError):
                    feed(lab, 8, False, resilient=True, owner=owner)
                self.assertTrue(c.holding.is_set())
                self.assertEqual((c.early_holds, c.resumes, g.sessions), (2, 1, 1))
                feed(lab, 3, False, resilient=True, owner=owner, stop=True)
                time.sleep(.5)
                self.assertEqual((g.sessions, c.holds, c.resumes, g.failures), (1, 2, 2, 0))
                self.assertFalse(g.ready.is_set())
            for mock in lab.mocks:
                self.assertEqual(len(mock.captures), 1)
                self.assertFalse(mock.errors)
                rows = read_arrivals(mock.directory / "arrival-0.csv")
                for samples in rows.values():
                    self.assertLess(max(b[0]-a[0] for a,b in zip(samples, samples[1:])), 1.3)
                    self.assertTrue(all(b[1] > a[1] for a,b in zip(samples, samples[1:])))
                    elapsed = samples[-1][0] - samples[0][0]
                    self.assertLess(abs(elapsed - (samples[-1][1]-samples[0][1])/1000), .45)
                with av.open(str(mock.directory / "wire-0.flv")) as stream:
                    for track in stream.streams:
                        track.codec_context.options = {"err_detect": "explode"}
                    silent = video = 0
                    for frame in stream.decode():
                        self.assertFalse(frame.is_corrupt)
                        if isinstance(frame, av.AudioFrame):
                            silent += int(abs(frame.to_ndarray()).max() < .0001)
                        else:
                            video += 1
                    self.assertGreater(silent, 100)
                    self.assertEqual(video, len(rows["v"]))

    @unittest.skipUnless(CACHE.is_file(), "Requires the existing synthetic fixture")
    def test_reconnect_stop_before_idr_and_late_cancel(self):
        from relay.continuity import END, RECOVER
        from relay.rtmp import amf, send
        with tempfile.TemporaryDirectory() as folder:
            with Lab(folder, 60, grace=12) as lab:
                g = lab.gateway
                owner = bytes(range(16))
                feed(lab, 3, False, resilient=True, owner=owner)
                self.assertTrue(g.continuity.holding.wait(2))
                time.sleep(.4)
                for identity in (bytes(16), owner):
                    with synthetic_client(lab) as conn:
                        send(conn, 20, amf("lgCancel") + identity, 1)
                        self.assertEqual(conn.recv(1), b"C")
                    time.sleep(.4)
                    self.assertEqual(g.ready.is_set(), identity != owner)
                feed(lab, 3, False, resilient=True)
                self.assertTrue(g.continuity.holding.wait(2))
                time.sleep(.4)
                with synthetic_client(lab) as conn:
                    send(conn, 20, RECOVER[3], 1)
                    send(conn, 20, END[3], 1)
                    time.sleep(.3)
                self.assertFalse(g.ready.is_set())
                self.assertFalse(g.continuity.holding.is_set())
                self.assertEqual(g.failures, 0)

    @unittest.skipUnless(CACHE.is_file(), "Requires the existing synthetic fixture")
    def test_loss_planned_break_return_and_explicit_stop(self):
        import av
        with tempfile.TemporaryDirectory() as folder:
            with Lab(folder, 60, grace=12) as lab:
                g = lab.gateway
                c = g.continuity
                for update in (False, True):
                    feed(lab, 4, False, continuity=True, update=update)
                    self.assertTrue(c.holding.wait(2))
                    previous = c.deadline
                    time.sleep(.4)
                    with synthetic_client(lab):
                        pass  # No IDR. Cannot reclaim or extend the session.
                    time.sleep(1.6)
                    self.assertEqual(previous, c.deadline)
                    self.assertEqual(lab.detector.read(), LIVE)
                feed(lab, 4, False, continuity=True, stop=True)
                time.sleep(.5)
                self.assertEqual((g.sessions, c.holds, c.resumes), (1, 2, 2))
                self.assertFalse(c.holding.is_set())
                self.assertFalse(g.ready.is_set())
                self.assertEqual(lab.detector.read(), IDLE)
            for mock in lab.mocks:
                self.assertEqual(len(mock.captures), 1)
                self.assertFalse(mock.errors)
                rows = read_arrivals(mock.directory / "arrival-0.csv")
                for kind, samples in rows.items():
                    steps = [b[1]-a[1] for a, b in zip(samples, samples[1:])]
                    self.assertGreater(min(steps), 0)
                    if kind == "v":
                        self.assertLessEqual(max(steps), 70)
                    else:
                        self.assertEqual(sum(dt > 1500 for dt in steps), 2)
                phases = []
                video = audio = 0
                with av.open(str(mock.directory / "wire-0.flv")) as source:
                    for stream in source.streams:
                        stream.codec_context.options = {"err_detect": "explode"}
                    for frame in source.decode():
                        self.assertFalse(frame.is_corrupt)
                        if isinstance(frame, av.AudioFrame):
                            audio += 1
                            continue
                        video += 1
                        self.assertEqual((frame.width, frame.height), (1920, 1080))
                        if video % 15 == 0:
                            slate = frame.to_ndarray(format="gray").mean() < 45
                            if not phases or phases[-1] != slate:
                                phases.append(slate)
                self.assertEqual((video, audio), (len(rows["v"]), len(rows["a"])))
                self.assertEqual(phases, [False, True, False, True, False])

    @unittest.skipUnless(CACHE.is_file(), "Requires the existing synthetic fixture")
    def test_planned_break_stays_short_with_resilient_sender(self):
        with tempfile.TemporaryDirectory() as folder:
            with Lab(folder, 35, grace=2) as lab:
                g = lab.gateway
                feed(lab, 2, False, resilient=True, update=True)
                self.assertTrue(g.continuity.holding.wait(1))
                self.assertLessEqual(g.continuity.deadline - time.monotonic(), 2)
                time.sleep(2.5)
                self.assertFalse(g.ready.is_set())
                self.assertEqual(lab.detector.read(), IDLE)

    @unittest.skipUnless(CACHE.is_file(), "Requires the existing synthetic fixture")
    def test_bounded_hold_and_legacy_disconnect(self):
        with tempfile.TemporaryDirectory() as folder:
            with Lab(folder, 30, grace=2) as lab:
                g = lab.gateway
                feed(lab, 1, False)
                time.sleep(.5)
                self.assertFalse(g.ready.is_set())
                self.assertEqual(g.continuity.holds, 0)
                feed(lab, 1, False, continuity=True)
                self.assertTrue(g.continuity.holding.wait(2))
                time.sleep(2.5)
                self.assertFalse(g.ready.is_set())
                self.assertEqual(lab.detector.read(), IDLE)
