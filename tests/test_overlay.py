from pathlib import Path
import hashlib
import json
import sys
import tempfile
import unittest

import numpy as np
import qrcode

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "tools"))
from device import RunError
from check_scroll import displacement
from overlay_preview import codes_in, continuous_aac, page_url, preview, summary, validate_page


class OverlayTests(unittest.TestCase):
    def test_cost_comparison_detects_stationary_and_advancing_text(self):
        line = np.random.default_rng(1).random(400)
        for step in (0, 3, 6, 7, 10, 13, 16):
            self.assertEqual(displacement(line, np.roll(line, -step)), step)

    def test_detects_aac_clock_resets_despite_decodable_packets(self):
        def timeline(*times):
            return [(1.5, t, 376, False) for t in times]
        self.assertTrue(continuous_aac(timeline(0, 23, 46, 70, 93)))
        self.assertFalse(continuous_aac(timeline(0, 23, 64, 87, 128)))
        self.assertFalse(continuous_aac(timeline(0, 23, 23)))
        self.assertFalse(continuous_aac([]))

    def test_overlay_origin_is_private_and_exact(self):
        for page in ("http://192.168.2.2:8100/overlay.html", "https://10.1.2.3:443/overlay.html"):
            self.assertEqual(validate_page(page), page)
        for page in ("http://127.0.0.1:8000/overlay.html", "https://example.org:443/overlay.html",
                     "http://10.1.2.3:80/overlay.html?secret", "http://name@10.1.2.3:80/overlay.html",
                     "http://10.1.2.3:80/api/v1/status", "file:///private", "//10.1.2.3:80/overlay.html", None):
            with self.assertRaises(RunError):
                validate_page(page)

    def test_owner_only_overlay_config(self):
        with tempfile.TemporaryDirectory() as folder:
            p = Path(folder) / "overlay"
            sample = "http://10.1.2.3:8000/overlay.html"
            p.write_text(json.dumps({"version": 1, "referenceUrl": sample}))
            p.chmod(0o640)
            with self.assertRaises(RunError):
                page_url(p)
            p.chmod(0o600)
            self.assertEqual(page_url(p), sample)
            link = p.with_suffix(".link")
            link.symlink_to(p)
            with self.assertRaises(RunError):
                page_url(link)
            p.write_text(json.dumps({"version": 1, "referenceUrl": sample, "enabledInG1": True}))
            with self.assertRaises(RunError):
                page_url(p)

    def test_qr_exact_case_and_redacted_output(self):
        message = "CaseSensitiveDemo"
        photo = np.asarray(qrcode.make(message).convert("L"))
        self.assertEqual(codes_in(photo), {hashlib.sha256(message.encode()).hexdigest()})
        self.assertNotIn(hashlib.sha256(message.upper().encode()).hexdigest(), codes_in(photo))
        safe = summary({"overlayQr": True, "scene": "html", "user": message, "password": message,
                        "lightningDigest": message, "events": [message], "source": message,
                        "error": "Invalid: " + message, "swaps": 900, "overlayReadErrors": 0})
        self.assertNotIn(message, json.dumps(safe))
        self.assertEqual(safe["swaps"], 900)

    def test_private_captures_are_bounded_before_any_device_connection(self):
        for seconds, verify in [(301, True), (3601, False), (0, False)]:
            with self.assertRaises(RunError):
                preview(seconds, verify)
