"""G1 gates. Missing evidence cannot silently qualify a profile."""
from wire import TEST_CODES


def check_segment(segment, header, need_audio, failures):
    v = segment["video"]
    a = segment["audio"]
    if not header["metadata"] or not header["avc_config"] or not header["first_idr"] or not header["headers_before_media"]:
        failures.append("Missing metadata, configuration or initial IDR")
    if segment["corrupt"] or segment["packet_mismatches"] or not segment["exact_counts"]:
        failures.append("Packet, timestamp or decode mismatch")
    if segment["markers"] != 0:
        failures.append("TV-only marker detected")
    if (v.get("codec_name") != "h264" or v.get("width") != 1920 or v.get("height") != 1080
            or v.get("field_order") != "progressive" or v.get("has_b_frames") != 0
            or v.get("color_space") != "bt709" or v.get("color_transfer") != "bt709"
            or v.get("color_primaries") != "bt709" or v.get("color_range") != "tv"):
        failures.append("Output differs from 1080p progressive SDR Rec.709 AVC without B-frames")
    if need_audio and (not header["aac_config"] or a.get("codec_name") != "aac" or a.get("profile") != "LC"
                       or a.get("channels") != 2 or a.get("sample_rate") != "44100" or not segment["decoded_audio"]):
        failures.append("Missing or incorrect AAC-LC stereo output")
    if not segment["decoded_video"]:
        failures.append("No decoded video")
    if segment["qr_mismatches"]:
        failures.append("QR mismatch or unreadable sample")


def check_window(window, trial, failures, missing, *, timed=False):
    video = window.get("video", {})
    audio = window.get("audio", {})
    preview = window.get("preview", {})
    fixture = trial["source"]["track"] == "fixture"
    interval = "first 5 min" if window.get("seconds") == 300 else "steady"
    if trial["encode"] and window.get("reconnected"):
        failures.append("Unexpected publisher reconnect")
        for kind, stream in (("video", video), ("audio", audio)):
            if (stream.get("max_arrival_gap_ms") or 0) > 1000:
                failures.append(f"{interval} {kind} arrival gap above one second")
        if window.get("missed_pct", 100) >= .5:
            failures.append(f"{interval} missed at least 0.5% of slots")
        if timed:
            missing.append("Uninterrupted flash/tone timeline")
    elif trial["encode"]:
        if not video.get("media_rate"):
            missing.append("Receiver timeline")
            return
        if not (29.7 <= video["media_rate"] <= 30.3 and 29.7 <= video["arrival_rate"] <= 30.3):
            failures.append(f"{interval} video rate outside 29.7–30.3 fps")
        if window.get("missed_pct", 100) >= .5 or window["device"].get("missed_pct", 100) >= .5:
            failures.append(f"{interval} missed at least 0.5% of slots")
        if window.get("backward_or_repeated"):
            failures.append(f"{interval} repeated or backwards program IDs")
        if video["nonincreasing"] or video["max_arrival_gap_ms"] > 1000 or video["max_pts_gap_ms"] > 1000:
            failures.append(f"{interval} video discontinuity")
        if video.get("longest_without_key_s", 100) > 4 or abs((video.get("key_median_s") or 0) - 2) > .2:
            failures.append(f"{interval} keyframe cadence")
        if trial["source"].get("audio") != "absent":
            if (audio.get("packets", 0) < 2 or audio.get("illegal_duration") or
                    audio["nonincreasing"] or audio["max_pts_gap_ms"] > 1000
                    or audio["max_arrival_gap_ms"] > 1000 or
                    abs(video["last_ms"] - audio["last_ms"]) > 150 or abs(video["first_ms"] - audio["first_ms"]) > 150):
                failures.append(f"{interval} audio discontinuity")
        latency = window.get("receiver_latency", {})
        trend = latency.get("delay_change_ms") if latency.get("paired_frames", 0) >= video['packets'] * .98 else None
        if (video["arrival_delay_change_ms"] if trend is None else trend) > 150:
            missing.append(f"Investigate {interval} receiver delay growth")
        if fixture and not window.get("source_unique_fps"):
            missing.append("Decoded fixture IDs")
        if trial["preview"]:
            if window.get("matches", 0) < 5:
                missing.append("Five display and receiver counter matches")
            if window.get("matched_qrs") != list(TEST_CODES) or window.get("matched_animations") != [False, True]:
                missing.append("QR and animation changes in matched frames")
        if fixture and timed:
            av = window.get("av", {})
            if not av.get("start_middle_end") or window["seconds"] < 1800:
                missing.append("30-minute flash and tone evidence")
            elif av["max_abs_ms"] > 150 or av["change_ms"] > 80 or av["range_ms"] > 80:
                failures.append("Flash/tone skew or change exceeds 150/80 ms")
    if trial["preview"]:
        if not preview.get("surface_fps"):
            missing.append("Display layer timestamps")
        else:
            if fixture and preview["surface_fps"] < 27:
                failures.append(f"{interval} fixture display rate below 27 fps")
            if preview["surface_gap_ms"] > 500:
                failures.append(f"{interval} display gap above 500 ms")
        if fixture and preview.get("fixture_to_surface_ms", {}).get("p95", 0) >= 500:
            failures.append(f"{interval} preview delay p95 at least 500 ms")


def decision(trial):
    name = trial["id"]
    failures = []
    missing = []
    limits = []
    components = trial["components"]
    if trial["preview"]:
        width, height = components.get("previewWidth"), components.get("previewHeight")
        if not (width and height):
            missing.append("TV buffer dimensions")
        elif (width, height) != (1920, 1080):
            limits.append(f"Reduced TV preview {width}×{height}")
    counts = trial["counters"]
    segments = trial["segments"]
    if trial.get("error"):
        if trial.get("received") or trial["error"].startswith(("encoder/", "decoder/", "egl/", "render/")):
            failures.append(trial["error"])
        else:
            missing.append(trial["error"])
    if not trial.get("elapsed") or trial["elapsed"] < trial["seconds"] + trial["warmup"] - .05:
        missing.append("Continuous requested duration")
    for component in (["Decoder", "Encoder"] if trial["encode"] else ["Decoder"]):
        selected = components.get("selected" + component)
        if not selected:
            missing.append(component + " identity")
        elif selected["software"]:
            failures.append("Software video " + component.lower())
        elif not selected["hardware"] or not selected["canonical"].lower().startswith(("omx.nvidia.", "c2.nvidia.")):
            missing.append("Confirmed NVIDIA " + component.lower())
        if name != "E" and counts["configured" + component] > 1:
            failures.append("Unplanned " + component.lower() + " restart")
    # The final status repeats the top-level error with a source location.
    # A failed connection before any media arrived leaves the hardware path
    # untested. A separate lifecycle error must still count as a failure.
    unexpected = dict(trial["unexpected"])
    if trial.get("error") and unexpected.get("error") == trial["error"]:
        unexpected.pop("error")
        unexpected.pop("location", None)
    if unexpected:
        failures.append("App or preview lifecycle error")
    if components.get("wifiHintReleased") is False:
        failures.append("Wi-Fi latency request was not released")
    elif components.get("wifiHintHeld") and components.get("wifiHintReleased") is None:
        missing.append("Wi-Fi latency request release")
    if components.get("wifiObserverRemoved") is False:
        failures.append("Wi-Fi timing listener was not removed")
    elif components.get("wifiObserver") and components.get("wifiObserverRemoved") is None:
        missing.append("Wi-Fi timing listener removal")
    health = trial.get("health") or {}
    if health.get("same_process") is False or health.get("anrs") or health.get("crashes"):
        failures.append("G1 process replacement, ANR or crash")
    if trial.get("decode_error") or trial.get("receiver_errors") or trial.get("fixture_errors"):
        failures.append("Transport or decoding error")
    if trial["encode"]:
        if not segments:
            missing.append("Independent decode")
        if name != "E" and len(segments) > 1:
            failures.append("Unexpected publisher reconnect")
        for index, s in enumerate(segments):
            header = trial["captures"][s.get("index", index)]
            check_segment(s, header, trial["source"].get("audio") != "absent", failures)
    if name in ("smoke", "camera-smoke"):
        missing.append("Short smoke only")
    if name == "E":
        faults = trial.get("faults", {})
        if not (faults.get("detach_count") == faults.get("attach_count") == 10 and
                faults.get("settings") and faults.get("mute_toggles") == 2 and faults.get("slow_injected")):
            missing.append("Complete UI and slow preview sequence")
        if (faults.get("max_ui_gap_ms") or 1001) > 1000 or not 29.7 <= (faults.get("ui_frame_rate") or 0) <= 30.3:
            failures.append("Receiver discontinuity during local controls")
        if faults.get("settings_visible") is False or faults.get("muted_states") != [False, True]:
            failures.append("Local settings or mute change did not take effect")
        if faults.get("slow_swaps") == 0 or not faults.get("preview_dropped"):
            missing.append("Slow TV swap and latest-frame drops")
        if (faults.get("preview_attachments") or 0) < 11:
            missing.append("Ten new EGL attachments")
        if any(not p["receiver_audio"] or not p["receiver_video"] for p in faults.get("ui_phases", [])):
            failures.append("Receiver missing audio or video in a UI interval")
        if any(p["observed"] is False for p in faults.get("ui_phases", [])):
            missing.append("Telemetry for each preview control")
        recovery = faults.get("recovery", [])
        if len(recovery) != 2 or any(r["restored_after_s"] is None or r["restored_after_s"] > 30 for r in recovery):
            failures.append("Missing or late RTSP/RTMP recovery")
        if faults.get("rtsp_sessions") != 2 or faults.get("publisher_sessions") != 3:
            failures.append("Unexpected duplicate or missing session")
    elif "steady" in trial and name not in ("smoke", "camera-smoke"):
        check_window(trial["steady"], trial, failures, missing, timed=name == "A")
        if name.startswith("B-") and trial["steady"].get("mode", {}).get("consistent") is False:
            missing.append("Uninterrupted requested preview mode in the post-warm-up window")
        if name == "A":
            check_window(trial["five_minutes"], trial, failures, missing)
        if counts["rtspRetries"] or counts["publishRetries"] or counts["publishOverflows"]:
            failures.append("Unexpected session interruption")
    if counts["telemetryLost"]:
        missing.append("Complete device timing log")
    if counts["audioOverflow"] or counts["decoderOverflow"]:
        failures.append("Codec input queue overflow")
    if name != "E" and counts["audioDiscontinuities"]:
        missing.append("Review input audio timestamp discontinuities")
    if trial["resources"]["steady"]["continuous_severe_seconds"] >= 30:
        failures.append("Sustained severe thermal status")
    res = trial["resources"]
    if res.get("pss_mib_change", 0) > 8:
        missing.append("Review rising process memory")
    if max(res.get("queue_mean_change", {}).values(), default=0) > 3:
        missing.append("Review queue growth")
    if trial["preview"] and name in ("A", "C", "D"):
        observed = trial.get("observation") or {}
        present = trial.get("steady", {}).get("preview", {})
        observations = observed.get("history", []) + [observed]
        if any(item.get("visible") is False for item in observations):
            failures.append("Operator reported no TV picture")
        elif not observed.get("visible") and not present.get("present_time_valid"):
            missing.append("Physical TV observation")
        elif any(item.get("moving_smoothly") is False for item in observations):
            failures.append("Operator observed a preview problem")
        if any(item.get("tv_only_strip_visible") is False for item in observations):
            missing.append("Visible TV-only marker as a positive control")
        if not present.get("present_time_valid"):
            limits.append("Only compositor evidence available. Physical scanout time unknown")
    if name in ("C", "D"):
        decoded = components.get("decoded") or {}
        if any(decoded.get(k) != trial["source"].get(k) for k in ("width", "height")):
            missing.append("Verified camera decode dimensions")
        if trial["source"].get("audio") == "absent":
            limits.append("Camera has no audio")
        elif segments and all(s.get("silent_audio_units", -1) == s["decoded_audio"] for s in segments):
            missing.append("Camera audio is entirely silent")
    if trial["transport"] == "reverse":
        limits.append("ADB reverse transport only")
    if any(not (rule.get("preexisting") or rule.get("removed")) for rule in trial.get("runtime_rules") or []):
        missing.append("Confirmation of temporary rule removal")
    status = "FAIL" if failures else "UNVERIFIED" if missing else "CONDITIONAL" if limits else "PASS"
    return {"decision": status, "failures": sorted(set(failures)), "missing": sorted(set(missing)), "limits": limits}


def text_value(value):
    if value is None:
        return "unknown"
    if isinstance(value, float):
        return f"{value:.3f}".rstrip("0").rstrip(".")
    return str(value)


def table(rows):
    return ["| Measurement | Result |", "|---|---:|"] + [
        f"| {name} | {text_value(value)} |" for name, value in rows
    ]


def describe_window(name, window):
    v = window.get("video", {})
    a = window.get("audio", {})
    d = window.get("device", {})
    p = window.get("preview", {})
    sync = window.get("av", {})
    path = window.get("receiver_latency", {})
    rows = [
        ("Duration (s)", window["seconds"]), ("Expected program slots", window["expected_slots"]),
        ("Source rate from RTP timestamps (fps)", d.get("input_rate")),
        ("RTP arrival rate (fps)", d.get("input_arrival_rate")),
        ("Largest source arrival gap (ms)", d.get("max_input_gap_ms")),
        ("RTP to decoder dequeue p95 (ms)", d.get("input_to_decoder_ms", {}).get("p95")),
        ("RTP to render wake-up p95 (ms)", d.get("input_to_render_ms", {}).get("p95")),
        ("Incoming AAC access units/s", d.get("source_audio_au_rate")),
        ("Distinct decoded texture timestamps/s", d.get("distinct_texture_fps")),
        ("Repeated textures", d.get("repeated_textures")), ("Missed render slots", d.get("missing_scheduled")),
        ("Render p95 (ms)", d.get("render_ms", {}).get("p95")), ("Start of render to AVC p95 (ms)", d.get("encode_ms", {}).get("p95")),
    ]
    if v:
        rows += [
            ("Independent AVC frames", v["packets"]), ("Arrival rate (fps)", v.get("arrival_rate")),
            ("Media timestamp rate (fps)", v.get("media_rate")), ("Video rate (kb/s)", v.get("kbps")),
            ("Missing program slots", window.get("missing_slots")), ("Missing slots (%)", window.get("missed_pct")),
            ("Largest arrival gap (ms)", v.get("max_arrival_gap_ms")),
            ("Largest PTS gap (ms)", v.get("max_pts_gap_ms")),
            ("Median / longest key interval (s)", f"{v.get('key_median_s')} / {v.get('key_max_s')}"),
            ("Relative arrival delay change (ms)", v.get("arrival_delay_change_ms")),
            ("Clock offset change (ms)", path.get("offset_change_ms")),
            ("Encoder to receiver p95 (ms)", path.get("encode_to_receiver_ms", {}).get("p95")),
            ("Encoder to receiver delay change (ms)", path.get("delay_change_ms")),
            ("Audio rate (kb/s)", a.get("kbps")), ("Maximum audio PTS gap (ms)", a.get("max_pts_gap_ms")),
        ]
        if "source_unique_fps" in window:
            rows += [("Decoded unique fixture IDs/s", window["source_unique_fps"]),
                     ("Repeated / skipped source IDs", f"{window['source_id_repeats']} / {window['source_id_jumps']} jumps")]
        elif "camera_motion_proxy_fps" in window:
            rows.append(("Independent camera motion proxy (frames/s)", window["camera_motion_proxy_fps"]))
    if p:
        rows += [("Submitted swaps/s", p["submitted_fps"]), ("Display timing source", p.get("timestamp_source")),
                 ("Display layer updates/s", p.get("surface_fps")),
                 ("Largest display gap (ms)", p.get("surface_gap_ms")), ("Swap p95 (ms)", p["swap_ms"].get("p95")),
                 ("Fixture to display layer p95 (ms)", p.get("fixture_to_surface_ms", {}).get("p95")),
                 ("Clock half-RTT p95 (ms)", p.get("clock_half_rtt_ms")),
                 ("Matched counters with QR and animation", window.get("matches"))]
    if sync:
        rows += [("Flash/tone pairs", sync["pairs"]), ("Measured flash times from interval start (s)",
                  sync.get("flash_times_s")), ("Start / middle / end skew (ms)",
                  " / ".join(text_value(sync.get(k)) for k in ("first_ms", "middle_ms", "last_ms"))),
                 ("Worst absolute skew (ms)", sync.get("max_abs_ms")), ("Start to end change (ms)", sync.get("change_ms"))]
    return ["", f"### {name}", "", *table(rows)]


def describe_trial(trial):
    hardware = trial["components"]
    lines = ["", f"## {trial['id']} · {trial['decision']}", ""]
    for label, key in (("Failed", "failures"), ("Pending", "missing"), ("Limits", "limits")):
        if trial[key]:
            lines += [f"**{label}**  " + ". ".join(trial[key]) + ".", ""]
    lines += [f"Input {trial['source']['width']}×{trial['source']['height']} from {trial['source']['track']}. "
              f"Transport {trial['transport']}. Startup {text_value(trial.get('startup_seconds'))} s. "
              f"Warm-up {trial['warmup']} s.", ""]
    for key in ("selectedDecoder", "selectedEncoder"):
        codec = hardware.get(key)
        if codec:
            lines.append(f"- {key[8:]} `{codec['name']}`")
    if trial.get("media_service"):
        lines.append("- Android media service reported " + ", ".join(f"`{c}`" for c in trial["media_service"]))
    if hardware.get("playoutLeadUs"):
        lines.append(f"- Scheduled input lead {hardware['playoutLeadUs'] / 1000:g} ms")
    if trial["preview"] and hardware.get("previewWidth"):
        lines.append(f"- Local TV buffer {hardware['previewWidth']}×{hardware['previewHeight']}")
    if hardware.get("presentClockRejected"):
        lines.append("- The Shield reported an unreliable presentation clock. EGL timing measures compositor latches.")
    if hardware.get("serverWaitLimitNs") is not None:
        lines.append(f"- GLES reported GL_MAX_SERVER_WAIT_TIMEOUT of {hardware['serverWaitLimitNs']} ns. "
                     "This driver limit does not measure time spent waiting.")
    if trial.get("observation"):
        observation = trial["observation"]
        lines.append(f"- Operator observed TV picture {text_value(observation.get('visible'))}, "
                     f"smooth motion {text_value(observation.get('moving_smoothly'))}, "
                     f"TV-only strip {text_value(observation.get('tv_only_strip_visible'))}")
    counters = trial["counters"]
    lines += ["", *table([
        ("RTP sequence gaps", counters.get("rtpGaps")),
        ("Incomplete pictures", counters.get("incompleteFrames")),
        ("Repeated SDP parameter sets", counters.get("repeatedConfig")),
        ("RTP timestamp gaps", counters.get("sourceGaps")),
        ("Late decoder releases", counters.get("lateDecode")),
        ("Program slots skipped during stale input", counters.get("staleSlots")),
        ("Scheduled source decimations", counters.get("scheduledDecimation")),
        ("Extra source callbacks per latch, total", counters.get("decimated")),
        ("Frames dropped by preview", counters.get("previewDropped")),
        ("TV ready / read fence timeouts", f"{text_value(counters.get('previewReadyTimeout'))} / "
                                         f"{text_value(counters.get('previewReadTimeout'))}"),
        ("Nested ADTS headers removed", counters.get("adtsUnits")),
        ("Audio timeline resets", counters.get("audioDiscontinuities")),
        ("Audio preroll evictions", counters.get("audioPrerollEvictions")),
        ("RTSP / RTMP retries", f"{counters.get('rtspRetries')} / {counters.get('publishRetries')}"),
        ("Publisher overflows", counters.get("publishOverflows")),
    ])]
    if trial["segments"]:
        lines += ["", f"Independently decoded {sum(s['decoded_video'] for s in trial['segments']):,} AVC frames "
                  f"and {sum(s['decoded_audio'] for s in trial['segments']):,} AAC access units. "
                  f"Detected {sum(s['markers'] for s in trial['segments'])} TV-only markers and "
                  f"{sum(s['packet_mismatches'] for s in trial['segments'])} wire/packet discrepancies."]
        first = trial["segments"][0]
        video, audio = first["video"], first["audio"]
        lines += ["", f"Fedora decoded {video.get('width')}×{video.get('height')} {video.get('field_order')} "
                  f"{video.get('codec_name')} ({video.get('profile')}, {video.get('color_space')})."]
        if audio:
            lines.append(f"Audio {audio.get('codec_name')} {audio.get('profile')}, "
                         f"{audio.get('sample_rate')} Hz, {audio.get('channels')} channels.")
        lines += ["", "QR values " + ", ".join(f"`{code}`" for code in first["qr_values"]) +
                  f". Unreadable or wrong samples across all segments {sum(s['qr_mismatches'] for s in trial['segments'])}."]
        if first.get("luma_samples"):
            lines += ["", f"Decoded AAC peak {text_value(first.get('peak_amplitude'))} of full scale. "
                      f"Access units below the 0.0001 amplitude threshold {first.get('silent_audio_units')}."]
            lines += ["", f"Camera-only luma p5 / median / p95 {first['luma_levels']} on the 8-bit scale. "
                      f"Median horizontal edge magnitude {first['luma_edge_median']}, "
                      f"contrast {first['luma_contrast_median']}. These describe the recorded scene. "
                      "An objective fidelity comparison requires a synchronized source reference."]
    if trial.get("runtime_rules"):
        removed = [str(rule["port"]) for rule in trial["runtime_rules"] if rule.get("removed")]
        if removed:
            lines += ["", "Verified removal of paired-device TCP rules on " + ", ".join(removed) + "."]
    if trial.get("sender_tcp"):
        lines += ["", "### Shield TCP observations", "",
                  "Each row covers one publisher connection. Totals end at the last sampled program slot. "
                  "Smoothed round-trip times come from periodic samples. The other extremes include slow writes. "
                  "A retransmission can be spurious. The counters cannot locate a radio fault. "
                  "ADB reverse measurements describe just the loopback leg.", "",
                  "| Connection | Last slot | Data segments sent | Retransmissions | p95 RTT (ms) | "
                  "Max timeout (ms) | Min congestion window | Max unacknowledged | Max backoff |",
                  "|---:|---:|---:|---:|---:|---:|---:|---:|---:|"]
        for data in trial["sender_tcp"]:
            cells = [text_value(data[k]) for k in ("connection", "last_slot", "data_segs_out", "total_retrans")]
            cells.append(text_value(data["periodic_srtt_ms"].get("p95")))
            cells += [text_value(data[k]) for k in ("max_rto_ms", "min_cwnd", "max_unacked", "max_backoff")]
            lines.append("| " + " | ".join(cells) + " |")
    if trial.get("receiver_tcp") or trial.get("fixture_tcp") or trial.get("receiver_tcp_samples"):
        lines += ["", "### Fedora TCP observations", "",
                  "Out-of-order receive counts cannot establish the packet loss rate or its cause. "
                  "Retransmissions count packets sent again by Fedora. "
                  "On an ADB tunnel these are only loopback socket counters.", "",
                  "| Socket | Observation | Data segments in | Data segments out | Out of order | Retransmissions |",
                  "|---|---|---:|---:|---:|---:|"]
        entries = [(name, f"Close {n + 1}", data) for name in ("receiver", "fixture")
                   for n, data in enumerate(trial.get(name + "_tcp") or [])]
        entries += [("receiver", f"Sample on connection {sample['app_connection']}", sample["tcp_info"])
                    for sample in trial.get("receiver_tcp_samples", [])]
        for name, label, counters in entries:
            cells = [name, label] + [text_value(counters.get(k)) for k in (
                "data_segs_in", "data_segs_out", "rcv_ooopack", "total_retrans")]
            lines.append("| " + " | ".join(cells) + " |")
    if trial.get("reconnections"):
        lines += ["", "### Publish timeline resets", "",
                  "This run fails continuity. Counts and rates across connections use original host arrival times. "
                  "PTS and key intervals are checked within individual connections. Media rate and PTS drift "
                  "across resets are unknown. Slot jumps come from the decoded counter. No timestamp was rewritten.",
                  "", "| Connection | Last slot | Next slot | Missing slots | Arrival gap (ms) | New PTS (ms) |",
                  "|---:|---:|---:|---:|---:|---:|"]
        for change in trial["reconnections"]:
            cells = [text_value(change[k]) for k in ("new_connection", "last_slot", "next_slot", "missing_slots",
                                                     "arrival_gap_ms", "first_new_pts_ms")]
            lines.append("| " + " | ".join(cells) + " |")
        lines += ["", "| Connection | Video frames | Audio units | Valid initial IDR | Max video gap (ms) | "
                  "Media fps | AVC kb/s | Longest key interval (s) |", "|---:|---:|---:|---|---:|---:|---:|---:|"]
        for segment in trial["segments"]:
            timing = segment["video_packets"]
            header = trial["captures"][segment["index"]]
            cells = [segment["index"], segment["decoded_video"], segment["decoded_audio"], header["first_idr"],
                     timing.get("max_arrival_gap_ms"), timing.get("media_rate"), timing.get("kbps"),
                     timing.get("key_max_s")]
            lines.append("| " + " | ".join(map(text_value, cells)) + " |")
    if "warmup_metrics" in trial:
        lines += describe_window("Warm-up excluded from the gates", trial["warmup_metrics"])
    if "five_minutes" in trial:
        lines += describe_window("First five measured minutes", trial["five_minutes"])
    if "steady" in trial:
        lines += describe_window("Full measured interval", trial["steady"])
    if "first_600" in trial:
        lines += ["", "### B mode validation", "",
                  "| Interval (s) | TV swaps | Status samples | Unexpected status | Mode held |",
                  "|---|---:|---:|---:|---|"]
        for key in ("first_600", "steady"):
            mode = trial[key]["mode"]
            start = mode["from_first_media_s"]
            lines.append(f"| {start}–{start + mode['seconds']} | {mode['submitted_swaps']} | "
                         f"{mode['status_samples']} | {mode['unexpected_status']} | {mode['consistent']} |")
    writes = trial.get("steady", {}).get("device", {}).get("publisher_writes", {})
    if writes or hardware.get("wifiHintHeld") is not None:
        lines += ["", "### Publisher and Wi-Fi", "",
                  "The latency request records Android lock state. Actual radio behavior is unknown.", ""]
        measurements = [
            ("Wi-Fi latency request held at startup", hardware.get("wifiHintHeld")),
            ("Request released", hardware.get("wifiHintReleased")),
        ]
        if hardware.get("wifiObserver"):
            intervals = trial.get("wifi_timing", {}).get("interval_s", {})
            measurements += [
                ("Passive scan completion notifications", hardware.get("wifiScanSignals") or 0),
                ("Mean interval between observed notifications (s)", intervals.get("mean")),
                ("Timing listener removed", hardware.get("wifiObserverRemoved")),
            ]
        if hardware.get("sendQueueLimit"):
            measurements += [
                ("Send queue capacity (packets)", hardware["sendQueueLimit"]),
                ("Highest observed queue depth at enqueue (packets)", hardware.get("sendQueueHighWater")),
            ]
        lines += table(measurements)
        if writes:
            lines += ["", "The queue enforces a two-second age limit. The one-second arrival limit still applies. "
                      "Each timed operation sends one AVC packet and any preceding AAC packets. "
                      "Periodic samples cover every 30th slot. Counts also include slow calls between samples "
                      "and interrupted writes.", ""]
            lines += table([
                ("Periodic samples", writes["samples"]),
                ("Periodic p95 (ms)", writes["sampled_ms"].get("p95")),
                ("Calls taking at least 50 ms", writes["at_least_50_ms"]),
                ("Calls taking more than one second", writes["over_one_second"]),
                ("Longest slow call (ms)", writes["slowest_ms"]),
                ("Longest slow call (program slot)", writes["slowest_slot"]),
            ])
    texture = trial.get("steady", {}).get("device", {}).get("texture_timing", {})
    if texture:
        lines += ["", "### Image acquisition", "",
                  f"Every 30th slot with a new image contributes to the {texture['samples']} periodic samples. "
                  f"All {texture['over_8_ms']} acquisitions over 8 ms are also recorded. The longest recorded "
                  f"acquisition was on slot {texture['longest_recorded_slot']}.", "",
                  "| Stage | Periodic p95 (ms) | During longest recorded acquisition (ms) |",
                  "|---|---:|---:|"]
        for key, label in (("update_image", "SurfaceTexture update"), ("transform", "Transform matrix"),
                           ("accounting", "Counters and clock")):
            lines.append(f"| {label} | {text_value(texture['sampled_p95_ms'][key])} | "
                         f"{text_value(texture['longest_recorded_ms'][key])} |")
    stages = trial.get("steady", {}).get("preview", {}).get("stages", {})
    if stages:
        lines += ["", "### TV worker timing", "",
                  "The periodic sample uses every 30th program slot that reached this stage. "
                  "The slow count includes every duration of at least 8 ms, including unsampled slots. "
                  "A dash means no slow event. Swap time is reported separately.", "",
                  "| Stage | Samples | Sample p95 (ms) | Slow count | Longest slow event (ms) | Slot |",
                  "|---|---:|---:|---:|---:|---:|"]
        labels = {"queue": "Queued for display", "wait_ready": "Program GPU fence",
                  "blit": "Draw submission", "wait_read": "TV GPU fence", "frame_id": "Next frame ID",
                  "timing_query": "Post-swap timing query"}
        for stage, values in stages.items():
            cells = [labels.get(stage, stage), str(values["samples"]), text_value(values["sampled_ms"].get("p95")),
                     str(values["at_least_8_ms"]), text_value(values["slowest_ms"]) if values["at_least_8_ms"] else "—",
                     text_value(values["slowest_slot"]) if values["at_least_8_ms"] else "—"]
            lines.append("| " + " | ".join(cells) + " |")
    pauses = trial.get("steady", {}).get("preview", {}).get("interruptions", {})
    if pauses.get("over_500_ms"):
        lines += ["", "### Display gaps above 500 ms", "",
                  f"Total {pauses['over_500_ms']}. Up to ten longest gaps are shown. Counts refer to events "
                  "between successive display timestamps on the Shield. Texture acquisition shows the longest "
                  "overlapping call over 16 ms. Swap duration and the signed interval after that swap refer to "
                  "the frame ending the gap. Intervals can overlap. A coincidence cannot identify the cause.", "",
                  "| Program time (s) | Slots | Gap (ms) | Input pictures | Decoder releases | Input audio | "
                  "AVC output | Swaps | Texture acquisition (ms) | Swap (ms) | Timestamp after swap end (ms) |",
                  "|---:|---|---:|---:|---:|---:|---:|---:|---:|---:|---:|"]
        for item in pauses["longest"]:
            cells = [text_value(item.get(k)) for k in ("seconds", "slots", "gap_ms", "input_frames",
                     "decoder_releases", "input_audio", "encoder_frames", "swaps", "longest_texture_acquire_ms",
                     "swap_ms", "timestamp_after_swap_end_ms")]
            lines.append("| " + " | ".join(cells) + " |")
    gaps = trial.get("interruptions", {})
    if gaps.get("v_over_one_second") or gaps.get("a_over_one_second"):
        lines += ["", "### Receiver interruptions", "",
                  f"Over one second in steady state, video {gaps['v_over_one_second']}, "
                  f"audio {gaps['a_over_one_second']}. Up to ten longest video interruptions are shown. "
                  "The adjacent program IDs tie the two arrival times to encoder dequeue events. "
                  "Slow sends are matched by estimated clock overlap and can involve later frames. "
                  "The control round trip can indicate concurrent ADB delay. All gaps count toward the gate.", "",
                  "| At (s) | Adjacent slots | Arrival gap (ms) | PTS gap (ms) | Encoder gap (ms) | "
                  "Control RTT (ms) | Next 30 intervals (ms) | Longest overlapping send ≥50 ms (ms) |",
                  "|---:|---:|---:|---:|---:|---:|---:|---:|"]
        for item in gaps["worst_video"]:
            cells = [text_value(item[k]) for k in ("after_first_arrival_s", "adjacent_slots", "arrival_gap_ms",
                     "wire_pts_gap_ms", "encoder_gap_ms", "overlapping_status_rtt_ms", "next_30_intervals_ms")]
            cells.append(text_value((item.get("overlapping_slow_write") or {}).get("duration_ms")))
            lines.append("| " + " | ".join(cells) + " |")
    if trial.get("five_minute_trend"):
        lines += ["", "### Five-minute intervals after warm-up", "",
                  "Rates are frames per second. Gaps and delay are milliseconds. Delay measures encoder "
                  "output to receiver arrival. CPU is percent of one core. PSS is in MiB. "
                  "Full-interval checks also include gaps across row boundaries.", "",
                  "| Minute | RTP | Distinct textures | Received | Missed slots | Max arrival gap | Max PTS gap | "
                  "Delay p95 | TV layer | Max TV gap | CPU | PSS | Max thermal |",
                  "|---|---:|---:|---:|---:|---:|---:|---:|---:|---:|---:|---:|---:|"]
        for row in trial["five_minute_trend"]:
            minute = (row["from_first_media_s"] - trial["warmup"]) / 60
            cells = [text_value(row[key]) for key in ("source_fps", "texture_fps", "arrival_fps",
                     "missed_slots", "max_arrival_gap_ms", "max_pts_gap_ms", "arrival_p95_ms",
                     "display_fps", "display_gap_ms", "cpu_pct", "pss_mib", "thermal_max")]
            lines.append(f"| {minute:g}–{minute + row['seconds'] / 60:g} | " + " | ".join(cells) + " |")
    if "faults" in trial:
        r = trial["faults"]
        lines += ["", *table([("Detach / attach cycles", f"{r.get('detach_count')} / {r.get('attach_count')}"),
                              ("UI phase receiver rate (fps)", r.get("ui_frame_rate")),
                              ("UI phase largest gap (ms)", r.get("max_ui_gap_ms")),
                              ("Preview surface attachments", r.get("preview_attachments")),
                              ("Slow TV phase receiver rate (fps)", r.get("slow_phase_video_fps")),
                              ("Slow swaps / preview drops", f"{r.get('slow_swaps')} / {r.get('preview_dropped')}"),
                              ("Local mute states", r.get("muted_states")),
                              ("RTSP / publish sessions", f"{r.get('rtsp_sessions')} / {r.get('publisher_sessions')}")] +
                             [(item["test"] + " recovery (s)", item["restored_after_s"]) for item in r.get("recovery", [])])]
    r = trial["resources"]
    s = r["steady"]
    health = trial.get("health") or {}
    lines += ["", "### Device resources", "", *table([
        ("Same process throughout", health.get("same_process")),
        ("G1 ANR events", health.get("anrs")), ("G1 crash events", health.get("crashes")),
        ("Max status request RTT (ms)", trial.get("status_rtt_ms", {}).get("max")),
        ("CPU (% of one core)", s["cpu_one_core_pct"]), ("Mean PSS (MiB)", s["pss_mib"].get("mean")),
        ("Mean RSS (MiB)", s.get("rss_mib", {}).get("mean")),
        ("Mean graphics PSS (MiB)", s["graphics_mib"].get("mean")), ("GC cycles", s["gc_count"]),
        ("Thermal levels", s["thermal_levels"] or None), ("Power (W)", s["power_w"]),
        ("Last vs first steady 10-minute PSS (MiB)", r.get("pss_mib_change")),
        ("Released PSS (KiB)", (r.get("released_kb") or {}).get("pssKb")),
        ("Released graphics (KiB)", (r.get("released_kb") or {}).get("graphicsKb")),
    ])]
    if "first_10m" in r:
        lines += ["", "| Stable window | First 10 min | Last 10 min |", "|---|---:|---:|"]
        for label, key in (("CPU (% of one core)", "cpu_one_core_pct"), ("Process PSS (MiB)", "pss_mib"),
                           ("Process RSS (MiB)", "rss_mib"), ("Graphics (MiB)", "graphics_mib"),
                           ("Java allocated (MiB)", "java_mib"), ("Native allocated (MiB)", "native_mib"),
                           ("GC cycles", "gc_count")):
            values = [r[w].get(key) for w in ("first_10m", "last_10m")]
            cells = [text_value(v.get("mean") if isinstance(v, dict) else v) for v in values]
            lines.append(f"| {label} | {cells[0]} | {cells[1]} |")
        for name, label in (("java", "Java heap"), ("native", "Native heap"), ("code", "Code"),
                            ("stack", "Stack"), ("other", "Private other"), ("system", "System")):
            cells = [r[w].get("memory_breakdown_mib", {}).get(name, {}).get("mean")
                     for w in ("first_10m", "last_10m")]
            if any(v is not None for v in cells):
                lines.append(f"| {label} in Android memory summary (MiB) | {text_value(cells[0])} | "
                             f"{text_value(cells[1])} |")
        for key in s["queues"]:
            cells = [text_value(r[w]["queues"][key].get("mean")) for w in ("first_10m", "last_10m")]
            lines.append(f"| {key} (mean packets) | {cells[0]} | {cells[1]} |")
    return lines


def preview_cost(trials, interval="steady"):
    metrics = {}
    for trial in trials:
        if not trial["id"].startswith("B-") or trial.get("elapsed", 0) < trial["seconds"] + trial["warmup"] - .05:
            continue
        resource = trial["resources"].get(interval)
        steady = trial.get(interval, {})
        if not resource or steady.get("mode", {}).get("consistent") is False:
            continue
        engine = steady.get("device", {})
        metrics[trial["id"][2:]] = {
            "cpu_pct": resource["cpu_one_core_pct"], "pss_mib": resource["pss_mib"].get("mean"),
            "graphics_mib": resource["graphics_mib"].get("mean"), "missed_pct": engine.get("missed_pct"),
            "render_p95_ms": engine.get("render_ms", {}).get("p95"),
            "encode_p95_ms": engine.get("encode_ms", {}).get("p95"),
            "power_w": resource["power_w"],
        }
    if metrics.keys() >= {"encode", "both", "preview"}:
        for label, mode in (("preview_increment", "encode"), ("encode_increment", "preview")):
            metrics[label] = {key: round(value - metrics[mode][key], 3)
                              if value is not None and metrics[mode][key] is not None else None
                              for key, value in metrics["both"].items()}
    return metrics


def report(session, trials, *, final):
    graded = [dict(t, **decision(t)) for t in trials]
    states = {t["decision"] for t in graded}
    ids = {t["id"] for t in graded}
    expected = {"baseline": {"A", "B-preview", "B-encode", "B-both", "E"},
                "qualification": {"C", "D"}, "faults": {"E"}, "encode-only": {"B-encode"}}.get(session["suite"], set())
    if "FAIL" in states:
        status = "FAIL"
    elif not final or session.get("error") or not graded or "UNVERIFIED" in states or expected - ids:
        status = "UNVERIFIED"
    elif "CONDITIONAL" in states:
        status = "CONDITIONAL"
    else:
        status = "PASS"
    output = {**session, "decision": status, "trials": graded, "outstanding": sorted(expected - ids)}
    cost = preview_cost(graded)
    comparison = "steady"
    if "preview_increment" not in cost:
        initial = preview_cost(graded, "first_600")
        if "preview_increment" in initial:
            cost, comparison = initial, "first_600"
    if cost:
        output["B_cost"] = cost
        output["B_cost_window"] = comparison
    lines = [f"# G1 {session['suite']} · {status}", "", f"Profile {session['profile']}, {session['transport']} transport.",
             "", f"Debug APK SHA-256 `{session.get('apk_sha256', 'unknown')}`."]
    if session.get("installed_sha256_verified"):
        lines += ["", "The SHA-256 of the installed G1 package matched the local APK."]
    for restart in session.get("resumed", []):
        lines += ["", f"**Collection restart · {restart['trial']}**  {restart['reason']}"]
    if session.get("error"):
        lines += ["", "Collection stopped. " + session["error"] + "."]
    if expected - ids:
        lines += ["", "Outstanding runs " + ", ".join(sorted(expected - ids)) + "."]
    if "preview_increment" in cost:
        lines += ["", "## B · Matched ten-minute comparisons", "",
                  ("All modes use the first 600 continuous seconds from first media, including startup. "
                   "The planned post-warm-up comparison was incomplete or changed modes. "
                   "The original trial decisions and both windows are retained." if comparison == "first_600" else
                   "All modes use the planned 600 seconds after warm-up."), "",
                  "Preview increment subtracts encode-only from both. Encode increment subtracts preview-only "
                  "from both. CPU is a percentage of one core. Memory is in MiB and latency in milliseconds. "
                  "Power is unknown without a wall meter.", "",
                  "| Mode | CPU | PSS | Graphics | Missed % | Render p95 | Encode p95 |", "|---|---:|---:|---:|---:|---:|---:|"]
        for mode, data in cost.items():
            cells = [text_value(v) for key, v in data.items() if key != "power_w"]
            lines.append("| " + mode.replace("_", " ") + " | " + " | ".join(cells) + " |")
    if graded:
        lines += ["", "Display timing uses the G1 SurfaceView. EGL frame IDs link the program counter to display "
                  "events where supported. The fallback uses matched SurfaceFlinger or compositor events. "
                  "Delay estimates include clock sampling uncertainty and exclude TV panel processing. "
                  "The raw arrival trend includes oscillator drift. The encoder-to-receiver measurement uses "
                  "interpolated device clock offsets from low-latency samples.",
                  "", "The camera motion proxy counts frames with mean absolute luminance changes above one level "
                  "in a region without program graphics. Texture timestamps separately measure input cadence."]
    for trial in graded:
        lines += describe_trial(trial)
    return output, "\n".join(lines) + "\n"
