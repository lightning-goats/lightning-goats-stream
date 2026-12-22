from pathlib import Path
import struct
import sys
import tempfile
import unittest

import numpy as np
import qrcode

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "tools"))
from check_transport import check
from device import RunError
from fixture import generate, nested_adts
from measurements import (arrival_interruptions, comparison_mode, connection_window, device_window,
                          display_window, preview_stages, read_events, receiver_latency, reconnect_records,
                          sender_counters, trend_row, wifi_timing, window)
from reporting import check_window
from run_g1 import trial_plan
from wire import decode_qr, decoded, flash_tone, packet_summary, span_ms, TEST_CODES


class MediaSuite(unittest.TestCase):
    def test_passive_wifi_timing_deduplicates_late_status_replies(self):
        samples = [{"monoNs": t * 10**9, "wifiScanSignalNs": seen * 10**9,
                    "hostNs": (t + 102) * 10**9, "rttNs": 10**7}
                   for t, seen in [(3, 2), (4, 2), (36, 35)]]
        data = wifi_timing(samples, [(100,), (140,)])
        self.assertEqual(data["signal_seconds_from_first_video"], [4, 37])
        self.assertEqual(data["interval_s"]["mean"], 33)
        self.assertEqual(data["observed"], 2)
        self.assertEqual(wifi_timing([{}], []), {})

    def test_unplanned_reconnect_keeps_raw_pts_and_all_frames(self):
        parts = [{"ids": np.array([i, i + 1]), "sources": np.array([]), "changed": np.array([True, True]),
                  "states": [{"index": 0, "slot": i}]} for i in (0, 60)]
        arrivals = [{"v": [(t, 0, 70000, 1), (t + .033, 33, 8100, 0)], "a": []} for t in (20, 22)]
        combined, records, transitions = reconnect_records(parts, arrivals)
        self.assertEqual(combined["frames"], 4)
        self.assertEqual([s["index"] for s in combined["states"]], [0, 2])
        self.assertEqual(transitions[0]["missing_slots"], 58)
        self.assertEqual(transitions[0]["arrival_gap_ms"], 1967)
        rows, stats = connection_window(arrivals, "v", 20, 23)
        self.assertEqual([row[1] for row in rows], [0, 33, 0, 33])
        self.assertEqual(stats["max_pts_gap_ms"], 33)
        self.assertEqual(stats["max_arrival_gap_ms"], 1967)
        self.assertIsNone(stats["key_max_s"])
        self.assertNotIn("media_rate", stats)
        gaps = arrival_interruptions({"e": []}, [], combined["ids"], records, 0, 3)
        self.assertIsNone(gaps["worst_video"][0]["wire_pts_gap_ms"])
        self.assertTrue(gaps["worst_video"][0]["new_connection"])
        events = {"r": np.empty((0, 4))}
        report = window({"preview": False}, events, {}, [], combined, records, 0, 3)
        self.assertEqual(report["distinct_program"], 4)
        self.assertEqual(report["missing_slots"], 86)
        self.assertEqual(report["camera_motion_proxy_fps"], 1.3333)
        failures, missing = [], []
        check_window(report, {"preview": False, "encode": True, "source": {"track": "12"}}, failures, missing)
        self.assertIn("Unexpected publisher reconnect", failures)
        self.assertIn("steady video arrival gap above one second", failures)
        self.assertEqual(window({"preview": False}, events, {}, [], combined, records, 2, 1)["distinct_program"], 2)
        with self.assertRaises(ValueError):
            reconnect_records(parts, arrivals[:1])

    def test_publisher_write_timing_counts_all_slow_calls_without_skewing_samples(self):
        with tempfile.TemporaryDirectory() as path:
            (Path(path) / "events.csv").write_text(
                "r,30,100,400,500\nr,55,200,600,700\n"
                "n,29,0,4000000000\nn,30,1000,1501000\nn,31,0,50000000\n"
                "n,33,0,1000000000\nn,52,0,1245000000\nn,60,0,4400000000\n")
            events = read_events(Path(path))
            writes = device_window(events, 30, 30)["publisher_writes"]
        self.assertEqual(writes["samples"], 1)
        self.assertEqual(writes["sampled_ms"]["p95"], 1.5)
        self.assertEqual(writes["at_least_50_ms"], 3)
        self.assertEqual(writes["over_one_second"], 1)
        self.assertEqual(writes["slowest_slot"], 52)
        self.assertEqual(writes["slowest_ms"], 1245)
        self.assertIsNone(device_window(events, 30, 1)["publisher_writes"]["slowest_ms"])

    def test_sender_socket_counters_never_span_a_reconnect(self):
        with tempfile.TemporaryDirectory() as path:
            (Path(path) / "events.csv").write_text(
                "k,30,1,5,12000,205000,25,14,0,543\nk,31,1,7,86000,400000,3,4,1,554\n"
                "k,55,2,0,10800,205000,30,10,0,-1\n")
            a, b = sender_counters(read_events(Path(path)))
        self.assertEqual((a["total_retrans"], a["data_segs_out"]), (7, 554))
        self.assertEqual((a["min_cwnd"], a["max_backoff"], a["max_rto_ms"]), (3, 1, 400))
        self.assertEqual(a["periodic_srtt_ms"]["p95"], 12)
        self.assertEqual(b["total_retrans"], 0)
        self.assertIsNone(b["data_segs_out"])
        self.assertEqual(b["periodic_srtt_ms"], {})
        self.assertEqual(sender_counters({}), [])

    def test_texture_timing_pairs_stages_of_same_acquisition(self):
        with tempfile.TemporaryDirectory() as path:
            (Path(path) / "events.csv").write_text(
                "r,30,100,400,500\nr,55,200,600,700\n"
                "g,0,600000000,1000,2000\ng,30,500000,50000,4000\ng,55,501000000,1000,5000\n")
            result = device_window(read_events(Path(path)), 30, 30)["texture_timing"]
        self.assertEqual(result["sampled_p95_ms"]["update_image"], .5)
        self.assertEqual(result["longest_recorded_slot"], 55)
        self.assertEqual(result["longest_recorded_ms"]["transform"], .001)
        self.assertEqual(result["over_8_ms"], 1)

    def test_encode_only_window_rejects_single_unreported_tv_swap(self):
        meta = {"first": 120, "preview": False}
        samples = [{"hostNs": int(1e9 * (120 + second)), "preview": False} for second in (1, 40, 604)]
        events = {"p": np.array([[18000, 0, 0]])}
        clean = comparison_mode(meta, events, samples, 0, 0, 600)
        self.assertTrue(clean["consistent"])
        invalid = comparison_mode(meta, events, samples, 0, 10, 600)
        self.assertFalse(invalid["consistent"])
        self.assertEqual(invalid["submitted_swaps"], 1)
        samples[0]["preview"] = True
        self.assertFalse(comparison_mode(meta, events, samples, 0, 0, 600)["consistent"])
        self.assertFalse(comparison_mode(meta, events, [], 0, 0, 600)["consistent"])

    def test_preview_stage_latency_separates_regular_samples_from_all_slow_calls(self):
        events = {"q": np.array([[0, 1, 100000000], [30, 1, 1500000], [31, 1, 510000000],
                                 [44, 1, 8000000], [60, 2, 2000000], [90, 2, 200000000]])}
        stages = preview_stages(events, 30, 60)
        self.assertEqual(stages["wait_ready"]["sampled_ms"]["p95"], 1.5)
        self.assertEqual(stages["wait_ready"]["at_least_8_ms"], 2)
        self.assertEqual(stages["wait_ready"]["slowest_ms"], 510)
        self.assertEqual(stages["wait_ready"]["slowest_slot"], 31)
        self.assertIsNone(stages["blit"]["slowest_ms"])
        self.assertEqual(preview_stages({}, 0, 500), {})

    def test_canary_adts_includes_two_consistent_frame_sizes(self):
        for n in (1, 512, 2041, 8184):
            block = bytes(n)
            packet = nested_adts(struct.pack(">HH", 16, n << 3) + block)
            self.assertEqual(struct.unpack(">HH", packet[:4]), (16, (n + 7) << 3))
            self.assertEqual(packet[4:7], b"\xff\xf1\x50")
            self.assertEqual((int.from_bytes(packet[7:10], "big") >> 5) & 8191, n + 7)
            self.assertEqual(packet[11:], block)
        for bad in (b"", b"\0\x10\0\x20z", struct.pack(">HH", 16, 8185 << 3) + bytes(8185)):
            with self.assertRaises(RunError):
                nested_adts(bad)

    def test_good_and_deliberately_bad_sources(self):
        with tempfile.TemporaryDirectory() as d:
            path = Path(d) / "known.mp4"
            for bad in (False, True):
                generate(path, bad=bad, program=True)
                report = decoded(path, fixture=True)
                self.assertEqual(report["frames"], 471 if bad else 512)
                self.assertEqual(report["markers"], 471 if bad else 0)
                self.assertEqual(report["corrupt"], 0)
                self.assertGreater(report["audio"], 720)
                self.assertEqual(max(np.diff(report["sources"]) % 512), 42 if bad else 1)
                self.assertAlmostEqual(span_ms(report["stamps"]), 1400 if bad else 33.33, delta=.5)
                sync = flash_tone(report["flashes"], report["tones"], 0, 17)
                self.assertEqual(sync["pairs"], 4)
                self.assertAlmostEqual(sync["max_abs_ms"], 500 if bad else 0, delta=3)

    def test_decode_only_whitelisted_qr(self):
        y = np.full((1080, 1920), 255, np.uint8)
        for code in (*TEST_CODES, "OTHER-CODE"):
            qr = qrcode.QRCode(box_size=6, border=4)
            qr.add_data(code)
            pixels = np.asarray(qr.make_image().convert("L"))
            y[710:710+pixels.shape[0], 1600:1600+pixels.shape[1]] = pixels
            self.assertEqual(decode_qr(y), code if code in TEST_CODES else "unreadable")

    def test_flash_tone_requires_references_across_whole_interval(self):
        cases = (([12, 16, 20], [2, 10, 10], False), ([11, 909, 1807], [1, 899, 1797], True),
                 ([13, 1809], [3, 3, 1799], False))
        for times, anchors, valid in cases:
            sync = flash_tone(times, [t + .060 for t in times], 10, 1810)
            self.assertEqual(sync["start_middle_end"], valid)
            self.assertEqual(sync["flash_times_s"], anchors)
            self.assertEqual(sync["max_abs_ms"], 60)

    def test_packet_discontinuities_and_keyframe_boundaries(self):
        data = [(i/30, round(i*1000/30), 12500, i % 60 == 0) for i in range(600)]
        report = packet_summary(data)
        self.assertAlmostEqual(report["kbps"], 3000, delta=1)
        self.assertEqual(report["key_median_s"], 2.0)
        self.assertEqual(report["nonincreasing"], 0)
        broken = packet_summary(data[:120] + [data[119]] + data[251:])
        self.assertGreater(broken["nonincreasing"], 0)
        self.assertGreater(broken["max_arrival_gap_ms"], 1000)
        self.assertGreater(broken["longest_without_key_s"], 4)

    def test_trends_exclude_warmup_and_do_not_reuse_boundary_samples(self):
        samples = [{"hostNs": (t + 12) * 10**9, "elapsedMs": 1000 * t, "cpuMs": 300 * t,
                    "thermal": (t // 10) % 3} for t in (0, 10, 20, 310, 320)]
        memory = [{"at": t, "pssKb": t * 1024} for t in (0, 10, 20, 310, 320)]
        a, b = [trend_row(left, {"seconds": 300}, 12, samples, memory) for left in (10, 310)]
        self.assertEqual((a["pss_mib"], b["pss_mib"]), (15, 315))
        self.assertEqual(a["cpu_pct"], 30)
        self.assertIsNone(a["arrival_fps"])

    def test_arrival_stall_is_separate_from_encoder_and_media_timing(self):
        arrivals = {"v": [(0, 0), (2, 10000), (4.1, 10033), (4.11, 10067)], "a": []}
        events = {"e": [(10000000, 100000000, 123), (10033333, 136000000, 123)]}
        samples = [{"hostNs": 4500000000, "rttNs": 1000000000}]
        result = arrival_interruptions(events, samples, [0, 300, 301, 302], arrivals, 10, 300)
        self.assertEqual(result["v_over_one_second"], 1)
        gap = result["worst_video"][0]
        self.assertEqual(gap["arrival_gap_ms"], 2100)
        self.assertEqual(gap["wire_pts_gap_ms"], 33)
        self.assertEqual(gap["encoder_gap_ms"], 36)
        self.assertEqual(gap["overlapping_status_rtt_ms"], 1000)
        self.assertIsNone(gap["next_30_intervals_ms"])
        self.assertFalse(arrival_interruptions(events, samples, [0], arrivals, 10, 300))
        self.assertIsNone(gap["overlapping_slow_write"])
        samples[0]["monoNs"] = 3500000000
        events["n"] = np.array([[305, 1000000000, 1049999999], [313, 1200000000, 2900000000],
                                [340, 3100000000, 6100000000]])
        result = arrival_interruptions(events, samples, [0, 300, 301, 302], arrivals, 10, 300)
        self.assertEqual(result["worst_video"][0]["overlapping_slow_write"],
                         {"slot": 313, "duration_ms": 1700, "clock_half_rtt_ms": 500})

    def test_direct_frame_ids_and_pending_are_distinct(self):
        events = {"p": np.array([[i, i*1000+1, i*1000+6] for i in range(30)]),
                  "t": np.array([[i, i*1000+12 if i > 0 else -2, i*1000+7] for i in range(30)])}
        result, slots = display_window(events, {}, [], 0, 30, {})
        self.assertEqual(result["submitted"], 30)
        self.assertEqual(result["surface_fps"], 29)
        self.assertEqual(result["timestamp_source"], "EGL display present")
        self.assertNotIn(0, slots)
        events["t"][5:, 1] = -1
        sparse, _ = display_window(events, {}, [], 0, 30, {})
        self.assertEqual(sparse["timestamp_source"], "EGL compositor latch")
        self.assertEqual(sparse["surface_fps"], 30)
        events["t"][:, 1] = -1
        fallback, _ = display_window(events, {}, [], 0, 30, {})
        self.assertFalse(fallback["present_time_valid"])
        self.assertEqual(fallback["timestamp_source"], "EGL compositor latch")

    def test_previous_fence_is_not_presentation(self):
        events = {"p": np.array([[i, i*1000+1, i*1000+6] for i in range(30)]),
                  "t": np.empty((0, 3))}
        surface = {i*1000+1: (i*1000-994, i*1000+6) for i in range(30)}
        result, _ = display_window(events, surface, [], 0, 30, {})
        self.assertFalse(result["present_time_valid"])
        self.assertEqual(result["timestamp_source"], "SurfaceFlinger ready")

    def test_long_display_gap_reports_activity_without_counting_boundary_twice(self):
        events = {
            "p": np.array([[0, 0, 3], [15, 499000000, 500000000], [31, 1033000000, 1034000000]]),
            "t": np.array([[0, -1, 5], [15, -1, 500000005], [31, -1, 1035000005]]),
            "l": np.array([[31, 510000000, 999000000]]),
            "i": np.array([[1, 0, 500000005], [2, 0, 600000000], [3, 0, 1035000005]]),
            "e": np.array([[1, 20000000, 14]]),
        }
        result, _ = display_window(events, {}, [], 0, 60, {})
        pauses = result["interruptions"]
        self.assertEqual(pauses["over_500_ms"], 1)
        row = pauses["longest"][0]
        self.assertEqual(row["slots"], [15, 31])
        self.assertEqual(row["gap_ms"], 535)
        self.assertEqual(row["longest_texture_acquire_ms"], 489)
        self.assertEqual(row["swap_ms"], 1)
        self.assertEqual(row["timestamp_after_swap_end_ms"], 1)
        self.assertEqual((row["input_frames"], row["encoder_frames"], row["swaps"]), (2, 0, 1))
        self.assertNotIn("input_audio", row)
        failures, missing = [], []
        trial = {"preview": True, "encode": False, "source": {"track": "12"}}
        check_window({"preview": result}, trial, failures, missing)
        self.assertEqual(failures, ["steady display gap above 500 ms"])

    def test_clock_skew_does_not_hide_buffer_growth(self):
        events = {"e": [(i*1000000, i*1000000000, 1000) for i in range(301)]}
        clock = [(int(i*1e9), int(i*1e9)+i*50000, 1000000) for i in range(0, 301, 30)]
        for slope in (0, .001):
            arrivals = [(i*(1.00005+slope) + .034,) for i in range(301)]
            result = receiver_latency(events, clock, np.arange(301)*30, arrivals)
            self.assertEqual(result["offset_change_ms"], 15)
            self.assertEqual(result["delay_change_ms"], 241 if slope else 0)
            self.assertGreaterEqual(result["encode_to_receiver_ms"]["p95"], 34)

    def test_strict_slot_threshold_and_gap(self):
        trial = {"encode": True, "preview": False, "source": {"track": "fixture", "audio": "absent"}}
        video = packet_summary([(i/30, round(i*1000/30), 12500, i % 60 == 0) for i in range(300)])
        window = {"seconds": 300, "video": video, "source_unique_fps": 30,
                  "device": {"missed_pct": 0}, "missed_pct": .499}
        failures, missing = [], []
        check_window(window, trial, failures, missing)
        self.assertFalse(failures or missing)
        window["missed_pct"] = .5
        video["max_arrival_gap_ms"] = 1001
        check_window(window, trial, failures, missing)
        self.assertEqual(len(failures), 2)

    def test_plans_are_full_length(self):
        self.assertEqual([(n, t) for n, t, _ in trial_plan("baseline", {})],
                         [("A", 1800), ("B-preview", 600), ("B-encode", 600), ("B-both", 600), ("E", 165)])
        camera = {t: {"track": t} for t in ("11", "12", "13")}
        self.assertEqual([(n, t, o["track"]["track"]) for n, t, o in trial_plan("qualification", camera)],
                         [("C", 3600, "12"), ("D", 900, "11")])

    def test_real_ffmpeg_to_private_receiver(self):
        result = check(seconds=3)
        self.assertTrue(all(result["capture"].values()))
        self.assertEqual({s["codec_name"] for s in result["streams"]}, {"h264", "aac"})
