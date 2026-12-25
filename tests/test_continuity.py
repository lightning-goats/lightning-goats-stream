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
