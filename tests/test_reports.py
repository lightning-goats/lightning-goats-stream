from pathlib import Path
import sys
import json
import tempfile
import unittest
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "tools"))
import campaign
from device import RunError
import observations
from reporting import decision, preview_cost


class ReportTests(unittest.TestCase):
    def test_transport_failure_before_first_frame_leaves_path_unverified(self):
        error = "rtsp/ConnectException"
        row = {"id": "A", "transport": "lan", "error": error, "received": 0,
               "preview": True, "encode": True, "components": {}, "segments": [],
               "unexpected": {"error": error, "location": "Rtsp.kt:31"},
               "counters": {"configuredDecoder": 0, "configuredEncoder": 0,
                            "telemetryLost": 0, "audioOverflow": 0, "decoderOverflow": 0,
                            "audioDiscontinuities": 0},
               "resources": {"steady": {"continuous_severe_seconds": 0}}}
        result = decision(row)
        self.assertEqual(result["decision"], "UNVERIFIED")
        self.assertIn(error, result["missing"])
        row["received"] = 1
        self.assertEqual(decision(row)["decision"], "FAIL")
        row["received"] = 0
        row["unexpected"]["previewShutdownStalled"] = True
        self.assertEqual(decision(row)["decision"], "FAIL")

    def test_no_false_cross_build_or_cross_route_pass(self):
        def result(suite, apk="first", transport="lan"):
            return (1, Path(suite), {"suite": suite, "apk_sha256": apk, "transport": transport})
        selected = campaign.match([result("qualification"), result("baseline", apk="second"),
                                   result("baseline", transport="reverse")])
        self.assertEqual(list(selected), ["qualification"])
        selected = campaign.match([result("baseline"), result("qualification")])
        self.assertEqual(set(selected), {"baseline", "qualification"})

    def test_failed_extension_and_incomplete_b_cannot_pass(self):
        rows = {k: {"decision": "PASS"} for k in ("A", "B-preview", "B-both", "E", "C")}
        self.assertEqual(campaign.decide(rows, "C"), "UNVERIFIED")
        rows["B-encode"] = {"decision": "PASS"}
        self.assertEqual(campaign.decide(rows, "C"), "PASS")
        self.assertEqual(campaign.decide(rows, "D"), "UNVERIFIED")
        rows["D"] = {"decision": "FAIL"}
        self.assertEqual(campaign.decide(rows, "C"), "PASS")
        self.assertEqual(campaign.decide(rows, "D"), "FAIL")
        rows["A"]["decision"] = "CONDITIONAL"
        self.assertEqual(campaign.decide(rows, "C"), "CONDITIONAL")
        rows["A"]["decision"] = "FAIL"
        self.assertEqual(campaign.decide(rows, "C"), "FAIL")

    def test_latest_completed_run_and_sibling_links(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            for i, name in enumerate(("baseline", "qualification", "z-old", "incomplete")):
                folder = root / name
                folder.mkdir()
                meta = {"finished": ("2", "3", "1", None)[i], "transport": "lan",
                        "apk_sha256": "f" * 64, "suite": name, "trials": []}
                (folder / "report.json").write_text(json.dumps(meta))
                (folder / "report.md").write_text("Run " + name)
            text = campaign.latest(root)
            self.assertIn("Run qualification", text)
            self.assertIn("baseline/report.md", text)
            result = json.loads((root / "g1-decision.json").read_text())
            self.assertEqual(result["profiles"]["12"]["decision"], "UNVERIFIED")

    def test_cost_requires_all_three_ten_minute_intervals(self):
        def trial(name, cpu, duration=610):
            return {"id": name, "elapsed": duration, "seconds": 600, "warmup": 10,
                    "resources": {"steady": {"cpu_one_core_pct": cpu, "pss_mib": {"mean": 120},
                                  "graphics_mib": {}, "power_w": None}}}
        rows = [trial("B-both", 51), trial("B-encode", 41), trial("B-preview", 30, 601)]
        self.assertNotIn("preview_increment", preview_cost(rows))
        rows[-1]["elapsed"] = 610
        self.assertEqual(preview_cost(rows)["preview_increment"]["cpu_pct"], 10)
        self.assertEqual(preview_cost(rows)["encode_increment"]["cpu_pct"], 21)

    def test_observations_only_during_active_interval(self):
        with tempfile.TemporaryDirectory() as directory, patch.object(observations, "EVIDENCE", Path(directory)):
            trial = Path(directory) / "live" / "C"
            trial.mkdir(parents=True)
            session = trial.parent / "session.json"
            session.write_text("{}")
            with self.assertRaises(RunError):
                observations.record("C", "smooth", "yes")
            (trial / "samples.jsonl").write_text(json.dumps({"running": True, "swaps": 50}) + "\n")
            observations.record("C", "stuttering", "yes")
            observations.record("C", "smooth", "yes")
            row = json.loads((trial / "observation.json").read_text())
            self.assertTrue(row["moving_smoothly"])
            self.assertFalse(row["history"][0]["moving_smoothly"])
            (trial / "run.json").write_text("{}")
            with self.assertRaises(RunError):
                observations.record("C", "smooth", "yes")
