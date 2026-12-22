from pathlib import Path
import io
import sys
import json
import runpy
import signal
import tempfile
import unittest
from unittest.mock import Mock, call, patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "tools"))
import campaign
from device import RunError
import observations
from measurements import analyze_trial
import run_g1
from reporting import decision, preview_cost


class ReportTests(unittest.TestCase):
    def test_foreground_termination_unwinds_cli(self):
        previous = signal.getsignal(signal.SIGTERM)
        stopped = []

        def interrupt():
            try:
                handler = signal.getsignal(signal.SIGTERM)
                self.assertIs(handler, signal.default_int_handler)
                handler(signal.SIGTERM, None)
            finally:
                stopped.append(True)

        try:
            with patch.object(sys, "argv", ["shield-poc", "check-transport"]), \
                    patch("check_transport.check", side_effect=interrupt), self.assertRaises(SystemExit) as end:
                runpy.run_path(str(run_g1.ROOT / "tools/poc.py"), run_name="__main__")
            self.assertEqual(end.exception.code, 130)
            self.assertEqual(stopped, [True])
        finally:
            signal.signal(signal.SIGTERM, previous)

    def test_tv_buffer_size_is_an_explicit_profile_restriction(self):
        components = {"selectedDecoder": {"hardware": True, "software": False,
                                          "canonical": "OMX.Nvidia.h264.decode"}}
        trial = {"id": "B-preview", "transport": "lan", "preview": True, "encode": False,
                 "elapsed": 610, "seconds": 600, "warmup": 10, "segments": [], "unexpected": {},
                 "components": components, "source": {"track": "fixture"},
                 "counters": {"configuredDecoder": 1, "telemetryLost": 0, "audioOverflow": 0,
                              "decoderOverflow": 0, "audioDiscontinuities": 0, "publishRetries": 0,
                              "publishOverflows": 0, "rtspRetries": 0},
                 "steady": {"seconds": 600, "preview": {"surface_fps": 30, "surface_gap_ms": 35}},
                 "resources": {"steady": {"continuous_severe_seconds": 0}}}
        self.assertIn("TV buffer dimensions", decision(trial)["missing"])
        components.update(previewWidth=1280, previewHeight=720)
        self.assertEqual(decision(trial)["decision"], "CONDITIONAL")
        self.assertEqual(decision(trial)["limits"], ["Reduced TV preview 1280×720"])
        components.update(previewWidth=1920, previewHeight=1080)
        self.assertEqual(decision(trial)["decision"], "PASS")
        components["wifiHintHeld"] = True
        self.assertEqual(decision(trial)["decision"], "UNVERIFIED")
        components["wifiHintReleased"] = False
        self.assertEqual(decision(trial)["decision"], "FAIL")
        components["wifiHintReleased"] = True
        self.assertEqual(decision(trial)["decision"], "PASS")
        trial["steady"]["preview"]["surface_gap_ms"] = 501
        self.assertEqual(decision(trial)["decision"], "FAIL")

    def test_memory_sampling_uses_only_scoped_system_counts(self):
        device = Mock()
        device.shell.return_value = ("Graphics: 6000\nNative Heap: 30200\nTOTAL PSS: 104000 TOTAL RSS: 209000"
                                     "\nPrivate Other: 1024\nCode: 2048\nSystem: 3072")
        reading = run_g1.memory(device)
        self.assertEqual(reading, {"graphicsKb": 6000, "nativeKb": 30200, "pssKb": 104000,
                                   "rssKb": 209000, "otherKb": 1024, "codeKb": 2048, "systemKb": 3072})
        device.shell.assert_called_once_with("dumpsys", "meminfo", "--local", run_g1.PACKAGE, timeout=6)
        from measurements import resource_window
        measured = resource_window([], [reading, {"codeKb": 4096}])
        self.assertEqual(measured["memory_breakdown_mib"]["code"]["mean"], 3)
        self.assertEqual(measured["memory_breakdown_mib"]["stack"], {})
        self.assertEqual(measured["memory_breakdown_mib"]["other"]["mean"], 1)

    def test_egl_telemetry_supersedes_duplicate_display_polls(self):
        control = Mock()
        control.call.return_value = {"latchTimeSupported": True, "events": [
            "p,1,1000,2000", "t,0,-2,-2", "t,1,-1,2400", "t,2,3000,2900"]}
        log, events = io.StringIO(), io.StringIO()
        state = run_g1.sample(control, log, events)
        self.assertEqual(state["latchEvents"], 2)
        self.assertEqual(len(events.getvalue().splitlines()), 4)
        self.assertFalse(run_g1.needs_surface_sample(state, 1, None))
        self.assertFalse(run_g1.needs_surface_sample(state, 101, 100))
        self.assertTrue(run_g1.needs_surface_sample(state, 104, 100))
        self.assertTrue(run_g1.needs_surface_sample({}, 0, None))

    def test_interrupted_trial_uses_last_sample_and_preserves_shortfall(self):
        with tempfile.TemporaryDirectory() as folder:
            path = Path(folder)
            meta = {"first": 100, "id": "A", "warmup": 10, "seconds": 1800,
                    "captures": [], "preview": True, "encode": True}
            (path / "run.json").write_text(json.dumps(meta))
            sample = {"hostNs": 140_000_000_000, "monoNs": 60_000_000_000, "rttNs": 1000000}
            (path / "samples.jsonl").write_text(json.dumps(sample) + "\n")
            data = analyze_trial(path)
            self.assertEqual(data["elapsed"], 40)
            self.assertIn("Interrupted", data["error"])
            self.assertEqual(data["steady"]["expected_slots"], 54000)

    def test_lan_pair_uses_one_build_and_only_opens_explicit_lease(self):
        for change in (True, False):
            with patch("run_g1.CONFIG"), patch("run_g1.Device"), patch("run_g1.Clip"), \
                    patch("run_g1.build", return_value={"apk_sha256": "same"}) as build, \
                    patch("lan_access.manage") as manage, patch("builtins.print"), \
                    patch("campaign.latest") as report, patch("run_g1._session") as session:
                session.side_effect = [({}, {"decision": "FAIL"}), ({}, {"decision": "PASS"})]
                self.assertEqual(run_g1.run_pair(change), 1)
                build.assert_called_once()
                report.assert_called_once()
                self.assertEqual(manage.call_args_list, [call(close=False), call(close=True)] if change else [])
                suites = []
                for invocation in session.call_args_list:
                    args, apk = invocation.args
                    suites.append((args.profile, args.suite))
                    self.assertEqual(args.transport, "lan")
                    self.assertFalse(args.temporary_firewall)
                    self.assertEqual(apk["apk_sha256"], "same")
                self.assertEqual(suites, [("fixture", "baseline"), ("instar-private", "qualification")])

    def test_pair_stops_on_interrupt_and_closes_only_its_lease(self):
        with patch("run_g1.CONFIG"), patch("run_g1.Device"), patch("run_g1.Clip"), \
                patch("run_g1.build"), patch("lan_access.manage") as manage, \
                patch("run_g1._session", return_value=({"error": "KeyboardInterrupt"}, {})) as session:
            self.assertEqual(run_g1.run_pair(True), 130)
            session.assert_called_once()
            self.assertEqual(manage.call_args_list, [call(close=False), call(close=True)])
            manage.reset_mock()
            manage.side_effect = RunError("existing lease")
            with self.assertRaises(RunError):
                run_g1.run_pair(True)
            manage.assert_called_once_with(close=False)

    def test_camera_intervals_precede_analysis_and_interrupt_still_finalizes(self):
        for abort in (False, True):
            with tempfile.TemporaryDirectory() as temp, patch.object(run_g1, "ROOT", Path(temp)), \
                    patch.object(run_g1, "EVIDENCE", Path(temp)), \
                    patch("run_g1.Device") as device, patch("run_g1.Clip"), patch("run_g1.challenge", return_value={}), \
                    patch("run_g1.inspect_tracks", return_value=[{"track": "12"}, {"track": "11"}]), \
                    patch("run_g1.collect") as collect, patch("analyze.summarize") as analyze, \
                    patch("builtins.print"):
                device.return_value.info = {}
                device.return_value.install.return_value = "same"
                history = []

                def record(*args, **kwargs):
                    history.append(args[3])
                    if abort and args[3] == "D":
                        raise KeyboardInterrupt
                    return {}

                collect.side_effect = record
                analyze.side_effect = lambda out, final: history.append("final" if final else "decode")
                args = run_g1.SimpleNamespace(suite="qualification", profile="instar-private",
                                              transport="lan", temporary_firewall=False)
                session, _ = run_g1._session(args, {"apk_sha256": "same"})
                self.assertEqual(history, ["C", "D", "final"])
                self.assertEqual(session.get("error"), "KeyboardInterrupt" if abort else None)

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

    def test_profile_table_does_not_infer_received_size_from_source_or_tv(self):
        segment = {"video": {"width": 1920, "height": 1080, "codec_name": "h264"},
                   "audio": {"sample_rate": "44100", "channels": 2, "codec_name": "aac", "profile": "LC"},
                   "decoded_video": 29, "decoded_audio": 42, "packet_mismatches": 0, "markers": 0}
        camera = {"id": "D", "decision": "CONDITIONAL", "source": {"width": 2560, "height": 1440},
                  "components": {"previewWidth": 1280, "previewHeight": 720},
                  "steady": {"video": {"kbps": 2998}, "matches": 18}, "segments": [segment]}
        selected = {"qualification": (Path("camera"), {"transport": "lan", "apk_sha256": "f" * 64,
                                                       "trials": [camera]})}
        data, markdown = campaign.aggregate(selected)
        self.assertIn("2560×1440 | 1280×720 | 1920×1080 | CONDITIONAL | **UNVERIFIED**", markdown)
        self.assertIn("aac LC, 44100 Hz, 2 ch", markdown)
        self.assertEqual(data["profiles"]["11"]["receiver"]["decoded_audio"], 42)
        self.assertFalse(data["profiles"]["12"]["receiver"])
        camera["segments"] = []
        self.assertIn("2560×1440 | 1280×720 | unknown", campaign.aggregate(selected)[1])
        selected["qualification"][1]["resumed"] = [{"trial": "D", "reason": "Interrupted test"}]
        partial, note = campaign.aggregate(selected)
        self.assertIn("Collection restart · D", note)
        self.assertEqual(partial["resumed"][0]["reason"], "Interrupted test")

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
        for row in rows:
            row["resources"]["first_600"] = row["resources"]["steady"]
            row["first_600"] = {"mode": {"consistent": True}}
        rows[1]["steady"] = {"mode": {"consistent": False}}
        self.assertNotIn("preview_increment", preview_cost(rows))
        self.assertEqual(preview_cost(rows, "first_600")["preview_increment"]["cpu_pct"], 10)
        rows[0]["first_600"]["mode"]["consistent"] = False
        self.assertNotIn("preview_increment", preview_cost(rows, "first_600"))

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
