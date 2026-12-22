"""Correlate the device clock, display layer, RTP source and independent RTMP evidence."""
import csv
import json

import numpy as np

from wire import (TEST_CODES, flash_tone, packet_summary, percent, span_ms, verify_capture)


def json_lines(path):
    if not path.is_file():
        return []
    with path.open() as fp:
        return [json.loads(line) for line in fp if line.strip()]


def rate(stamps):
    if len(stamps) < 2 or stamps[-1] <= stamps[0]:
        return None
    return round((len(stamps) - 1) / float(stamps[-1] - stamps[0]), 4)


def summary(values):
    if len(values) == 0:
        return {}
    return {"mean": round(float(np.mean(values)), 3), "p95": percent(values),
            "max": round(float(np.max(values)), 3)}


def read_events(directory):
    groups = {key: [] for key in ("i", "e", "p", "r", "l", "t", "d", "a", "q", "g", "n", "k")}
    event_file = directory / "events.csv"
    if event_file.exists():
        with event_file.open() as fp:
            for row in csv.reader(fp):
                groups[row[0]].append(tuple(map(int, row[1:])))
    widths = {"r": 4, "g": 4, "k": 9}
    return {k: np.asarray(v, dtype=np.int64).reshape(-1, widths.get(k, 3))
            for k, v in groups.items()}


def read_surface(directory):
    path = directory / "surface.csv"
    if not path.is_file():
        return {}
    with path.open() as fp:
        return {int(desired): (int(actual), int(ready)) for desired, actual, ready in csv.reader(fp)}


def cpu_percent(samples):
    if len(samples) < 2:
        return None
    first, last = samples[0], samples[-1]
    return round(100 * (last["cpuMs"] - first["cpuMs"]) /
                 max(1, last["elapsedMs"] - first["elapsedMs"]), 2)


def resource_window(samples, memory):
    queues = ("sendQueue", "videoQueue", "audioQueue", "interleaveQueue")
    values = {key: summary([s[key] for s in samples if key in s]) for key in queues}
    gc = [int(s["gc"]) for s in samples if s.get("gc") is not None]
    severe = 0.0
    since = None
    for state in samples:
        if (state.get("thermal") or 0) >= 3:
            if since is None:
                since = state["elapsedMs"]
            severe = max(severe, (state["elapsedMs"] - since) / 1000)
        else:
            since = None
    return {
        "cpu_one_core_pct": cpu_percent(samples), "samples": len(samples),
        "pss_mib": summary([s["pssKb"] / 1024 for s in memory if "pssKb" in s]),
        "rss_mib": summary([s["rssKb"] / 1024 for s in memory if "rssKb" in s]),
        "memory_breakdown_mib": {
            key: summary([s[key + "Kb"] / 1024 for s in memory if key + "Kb" in s])
            for key in ("java", "native", "code", "stack", "other", "system")
        },
        "graphics_mib": summary([s["graphicsKb"] / 1024 for s in memory if "graphicsKb" in s]),
        "native_mib": summary([s["nativeBytes"] / 1048576 for s in samples if "nativeBytes" in s]),
        "java_mib": summary([s["javaBytes"] / 1048576 for s in samples if "javaBytes" in s]),
        "gc_count": gc[-1] - gc[0] if gc else None, "queues": values,
        "clock_adjustment_ms": summary([s["sourceAdjustmentUs"]/1000 for s in samples if "sourceAdjustmentUs" in s]),
        "thermal_levels": sorted({s["thermal"] for s in samples if s.get("thermal") is not None}),
        "continuous_severe_seconds": round(severe, 1), "power_w": None,
    }


def resources(directory, meta, samples):
    memory = json_lines(directory / "memory.jsonl")
    first = meta.get("first", 0)
    start = meta["warmup"]
    end = start + meta["seconds"]

    def window(left, right):
        return resource_window([s for s in samples if left <= s["hostNs"]/1e9 - first < right],
                               [m for m in memory if left <= m["at"] < right])

    result = {"steady": window(start, end), "idle_kb": meta.get("idle_memory"),
              "released_kb": meta.get("released_memory"), "warmup": window(0, start)}
    if meta["seconds"] >= 1200:
        result["first_10m"] = window(start, start + 600)
        result["last_10m"] = window(end - 600, end)
        first_window, last_window = result["first_10m"], result["last_10m"]
        for key in ("pss_mib", "rss_mib", "graphics_mib", "java_mib", "native_mib"):
            if first_window[key] and last_window[key]:
                result[key + "_change"] = round(last_window[key]["mean"] - first_window[key]["mean"], 2)
        result["queue_mean_change"] = {
            k: round(last_window["queues"][k]["mean"] - first_window["queues"][k]["mean"], 2)
            for k, value in first_window["queues"].items() if value and last_window["queues"].get(k)
        }
    return result


def host_offset(clock, stamps):
    """Midpoint of the lowest-latency ADB sample in each 30s bucket."""
    best = {}
    for t, host, rtt in clock:
        bucket = t // 30_000_000_000
        if bucket not in best or rtt < best[bucket][2]:
            best[bucket] = (t, host, rtt)
    device, host, rtt = np.asarray(sorted(best.values())).T
    return np.interp(stamps, device, host - device), percent(rtt / 2e6)


def receiver_latency(events, clock, ids, video):
    # Independent arrival log minus the same program frame's encoder output
    # event, synchronized by ADB, so oscillator differences do not look like
    # accumulating RTMP latency. Always keep raw arrival vs PTS separately.
    if not clock or len(video) != len(ids):
        return {}
    enc = {round(pts * 30 / 1e6): stamp for pts, stamp, _ in events["e"]}
    pairs = [(enc[i], row[0]) for i, row in zip(ids, video) if i in enc]
    if len(pairs) < 2:
        return {}
    device, host = np.asarray(pairs).T
    offsets, uncertainty = host_offset(clock, device)
    delays = (host * 1e9 - device - offsets) / 1e6
    width = min(1800, max(1, len(pairs) // 5))
    trend = np.median(delays[-width:]) - np.median(delays[:width])
    return {"paired_frames": len(pairs), "encode_to_receiver_ms": summary(delays),
            "clock_half_rtt_ms": uncertainty, "offset_change_ms": round(float(offsets[-1] - offsets[0]) / 1e6, 2),
            "delay_change_ms": round(float(trend), 2)}


def reconnect_records(parts, arrivals):
    """Join pixel observations by index only. Keep separate RTMP time domains intact."""
    if len(parts) != len(arrivals) or any(len(p["ids"]) != len(a["v"]) for p, a in zip(parts, arrivals)):
        raise ValueError("Cannot correlate all decoded frames to their connections")
    received = {kind: [row for segment in arrivals for row in segment[kind]] for kind in ("v", "a")}
    received["connections"] = arrivals
    joined = {key: np.concatenate([p[key] for p in parts]) for key in ("ids", "changed", "sources")}
    joined.update(states=[], frames=0)
    transitions = []
    prior = None
    for index, (part, segment) in enumerate(zip(parts, arrivals)):
        for state in part["states"]:
            joined["states"].append(dict(state, index=joined["frames"] + state["index"], connection=index))
        joined["frames"] += len(part["ids"])
        if not segment["v"]:
            continue
        if prior is not None:
            last_slot, last_arrival = prior
            next_slot = int(part["ids"][0])
            transitions.append({
                "new_connection": index, "last_slot": last_slot, "next_slot": next_slot,
                "missing_slots": next_slot - last_slot - 1,
                "arrival_gap_ms": round(1000 * (segment["v"][0][0] - last_arrival), 3),
                "first_new_pts_ms": segment["v"][0][1],
            })
        prior = int(part["ids"][-1]), segment["v"][-1][0]
    return joined, received, transitions


def connection_window(connections, kind, begin, end):
    """Use host monotonic time across reconnects. Never subtract PTS across a reset."""
    rows, per_connection, key_intervals = [], [], []
    for index, segment in enumerate(connections):
        part = [packet for packet in segment[kind] if begin <= packet[0] < end]
        if not part:
            continue
        rows.extend(part)
        per_connection.append(dict(packet_summary(part), connection=index))
        keys = [row[1] for row in part if row[3]]
        key_intervals.extend(np.diff(keys) / 1000)
    result = {"packets": len(rows), "connections": per_connection}
    if len(rows) < 2:
        return rows, result
    duration = max(.001, rows[-1][0] - rows[0][0])
    result.update(arrival_rate=round((len(rows) - 1) / duration, 4),
                  kbps=round(sum(r[2] for r in rows[1:]) * 8 / duration / 1000, 2),
                  max_arrival_gap_ms=span_ms(np.asarray([r[0] for r in rows])),
                  max_pts_gap_ms=max((p["max_pts_gap_ms"] for p in per_connection if "max_pts_gap_ms" in p),
                                     default=None))
    if kind == "v":
        result.update(key_median_s=percent(key_intervals, 50), key_max_s=percent(key_intervals, 100))
    return rows, result


def sender_counters(events):
    """Last cumulative counters and sampled gauges, never merged across sockets."""
    result = []
    data = events.get("k")
    if data is None or not len(data):
        return result
    for connection in np.unique(data[:, 1]):
        rows = data[data[:, 1] == connection]
        # Slot, connection, retransmissions, smoothed RTT, retransmission
        # timeout, congestion window, unacknowledged, backoff, data segments.
        regular = rows[rows[:, 0] % 30 == 0]
        result.append({
            "connection": int(connection), "samples": len(rows), "periodic": len(regular),
            "last_slot": int(rows[-1, 0]), "total_retrans": int(rows[-1, 2]),
            "data_segs_out": int(rows[-1, 8]) if rows[-1, 8] >= 0 else None,
            "periodic_srtt_ms": summary(regular[:, 3] / 1000),
            "max_rto_ms": round(int(rows[:, 4].max()) / 1000, 3),
            "min_cwnd": int(rows[:, 5].min()), "max_unacked": int(rows[:, 6].max()),
            "max_backoff": int(rows[:, 7].max())
        })
    return result


def sender_stalls(events, samples):
    """Project slow write intervals onto the receiver clock. Avoid a slot-based join:
    the socket can accept many packets before its first blocked write.
    """
    writes = events.get("n")
    if writes is None or not len(writes) or not samples:
        return []
    slow = writes[writes[:, 2] - writes[:, 1] >= 50_000_000]
    if not len(slow):
        return []
    clock = [(s["monoNs"], s["hostNs"], s["rttNs"]) for s in samples]
    offsets, uncertainty = host_offset(clock, slow[:, 1])
    return [((a + offset) / 1e9, (b + offset) / 1e9,
             {"slot": int(slot), "duration_ms": round(int(b - a) / 1e6, 3),
              "clock_half_rtt_ms": uncertainty})
            for (slot, a, b), offset in zip(slow, offsets)]


def wifi_timing(samples, video):
    """Time only Android completion notifications. No scan results or network names."""
    stamps = np.unique([s["wifiScanSignalNs"] for s in samples if "wifiScanSignalNs" in s])
    if not len(stamps):
        return {}
    result = {"observed": len(stamps), "interval_s": summary(np.diff(stamps) / 1e9)}
    if len(video) > 1:
        clock = [(s["monoNs"], s["hostNs"], s["rttNs"]) for s in samples]
        offsets, uncertainty = host_offset(clock, stamps)
        host = (stamps + offsets) / 1e9
        t = np.array([row[0] for row in video])
        result.update(clock_half_rtt_ms=uncertainty,
                      signal_seconds_from_first_video=np.round(host - t[0], 3).tolist())
    return result


def arrival_interruptions(events, samples, ids, arrivals, warmup, duration):
    """Compare wire silences to the adjacent output slots, independent of clock offset."""
    video = arrivals["v"]
    if not video or len(video) != len(ids):
        return {}
    encoder = {round(pts * 30 / 1e6): stamp for pts, stamp, _ in events["e"]}
    stalls = sender_stalls(events, samples)
    output = {}
    for key in ("v", "a"):
        rows = arrivals[key]
        boundaries = set()
        if "connections" in arrivals:
            boundaries = set(np.cumsum([len(part[key]) for part in arrivals["connections"]]) - 1)

        def elapsed(row):
            return row[0] - video[0][0] if boundaries else row[1] / 1000

        breaks = [(b[0] - a[0], i) for i, (a, b) in enumerate(zip(rows, rows[1:]))
                  if b[0] - a[0] > 1 and warmup <= elapsed(a) and elapsed(b) < warmup + duration]
        output[key + "_over_one_second"] = len(breaks)
        if key != "v":
            continue
        worst = []
        for interval, i in sorted(breaks, reverse=True)[:10]:
            a, b = rows[i:i + 2]
            left, right = int(ids[i]), int(ids[i+1])
            longest = max((detail for start, end, detail in stalls if end > a[0] and start < b[0]),
                          key=lambda s: s["duration_ms"], default=None)
            # Status timestamps are request midpoints. Include requests whose
            # round trip overlapped the interruption, even when their midpoint did not.
            rtt = max((s["rttNs"] for s in samples
                       if s["hostNs"] + s["rttNs"] / 2 >= a[0] * 1e9
                       and s["hostNs"] - s["rttNs"] / 2 <= b[0] * 1e9), default=None)
            worst.append({
                "after_first_arrival_s": round(a[0] - video[0][0], 3),
                "arrival_gap_ms": round(interval * 1000, 2),
                "wire_pts_gap_ms": None if i in boundaries else b[1] - a[1],
                "new_connection": i in boundaries,
                "overlapping_slow_write": longest,
                "adjacent_slots": [left, right],
                "encoder_gap_ms": (round((encoder[right] - encoder[left]) / 1e6, 3)
                                   if left in encoder and right in encoder else None),
                "overlapping_status_rtt_ms": round(rtt / 1e6, 2) if rtt is not None else None,
                "next_30_intervals_ms": (round((rows[i+31][0] - b[0]) * 1000, 2)
                                         if i + 31 < len(rows) else None),
            })
        output["worst_video"] = worst
    return output


def display_interruptions(events, slots, stamps, start_slot):
    """Explain long gaps on one device clock. No inference about causation."""
    gaps = np.diff(stamps)
    indices = np.flatnonzero(gaps > 500_000_000)
    result = {"over_500_ms": len(indices), "longest": []}
    for i in sorted(indices, key=lambda j: gaps[j], reverse=True)[:10]:
        left, right = stamps[i:i + 2]
        row = {"seconds": round(float(slots[i] - start_slot) / 30, 3),
               "slots": [int(n) for n in slots[i:i + 2]], "gap_ms": round(float(right - left) / 1e6, 3)}
        # i, d and a are complete RTP pictures, decoder releases and input
        # audio units. e and p are AVC dequeue and completed TV swaps.
        for key, field, col in (("i", "input_frames", 2), ("d", "decoder_releases", 2),
                                ("a", "input_audio", 2), ("e", "encoder_frames", 1),
                                ("p", "swaps", 2)):
            data = events.get(key)
            if data is not None and len(data):
                times = data[:, col]
                row[field] = int(np.count_nonzero((times >= left) & (times < right)))
        spans = [float(end - begin) / 1e6 for _, begin, end in events.get("l", ())
                 if end > left and begin < right]
        row["longest_texture_acquire_ms"] = round(max(spans), 3) if spans else None
        # The delayed frame can have been submitted before a later slow
        # texture acquisition began. Match the timestamp to its own swap.
        swaps = events.get("p")
        if swaps is not None and len(swaps):
            hit = swaps[swaps[:, 0] == slots[i + 1]]
            if len(hit) == 1:
                _, begin, end = hit[0]
                row["swap_ms"] = round(float(end - begin) / 1e6, 3)
                row["timestamp_after_swap_end_ms"] = round(float(right - end) / 1e6, 3)
        result["longest"].append(row)
    return result


def preview_stages(events, start_slot, slots):
    # TV worker records a periodic sample (slot % 30 == 0) and every duration
    # at least 8 ms. Never use the latter to estimate a typical percentile.
    marks = events.get("q")
    if marks is None or not len(marks):
        return {}
    marks = marks[(marks[:, 0] >= start_slot) & (marks[:, 0] < start_slot + slots)]
    result = {}
    for i, key in enumerate(("queue", "wait_ready", "blit", "wait_read", "frame_id", "timing_query")):
        subset = marks[marks[:, 1] == i]
        if not len(subset):
            continue
        regular = subset[subset[:, 0] % 30 == 0]
        slow = subset[subset[:, 2] >= 8_000_000]
        result[key] = {
            "sampled_ms": summary(regular[:, 2] / 1e6),
            "samples": len(regular), "at_least_8_ms": len(slow),
            "slowest_ms": round(float(np.max(slow[:, 2])) / 1e6, 3) if len(slow) else None,
            "slowest_slot": int(slow[np.argmax(slow[:, 2]), 0]) if len(slow) else None,
        }
    return result


def display_window(events, surface, clock, start_slot, slots, meta):
    preview = events["p"]
    rows = preview[(preview[:, 0] >= start_slot) & (preview[:, 0] < start_slot + slots)]
    matched = [(int(slot), *surface[stamp], int(stamp))
               for slot, stamp, _ in rows if stamp in surface]
    result = {"submitted": len(rows), "swap_ms": summary((rows[:, 2] - rows[:, 1]) / 1e6),
              "submitted_fps": round(len(rows) * 30 / slots, 4),
              "matched_surface_frames": len(matched)}
    if stages := preview_stages(events, start_slot, slots):
        result["stages"] = stages
    # A frame ID connects each queried EGL display event to the actual slot.
    # Explicit invalid/pending events never count as presented frames.
    by_slot = {int(n): int(requested) for n, requested, _ in rows}
    egl = [(n, actual, latch) for n, actual, latch in events["t"] if n in by_slot]
    present = [(n, t) for n, t, latch in egl if t >= by_slot[n] and (latch <= 0 or t >= latch)]
    latched = [(n, latch) for n, _, latch in egl if latch >= by_slot[n]]
    result.update(egl_queries=len(egl), egl_valid_present=len(present), egl_latches=len(latched),
                  egl_early_present=sum(int(0 < t < by_slot[n]) for n, t, _ in egl))
    best = []
    if len(matched) >= 2:
        slot, actual, ready, requested = np.asarray(matched).T
        valid_time = np.mean(actual >= requested) >= .99
        result.update(distinct_actual_fps=round(len(np.unique(actual)) * 30 / slots, 4),
                      actual_gap_ms=span_ms(np.unique(actual) / 1e9),
                      actual_before_request=int(np.count_nonzero(actual < requested)))
        if valid_time:
            best = list(zip(slot[actual >= requested], actual[actual >= requested]))
            source = "SurfaceFlinger actual"
        else:
            best = list(zip(slot, ready))
            source = "SurfaceFlinger ready"
    else:
        valid_time = False
    if not valid_time and len(latched) >= 2:
        best, source = latched, "EGL compositor latch"
    if len(present) >= max(2, .95 * len(latched)) and result["egl_early_present"] <= len(egl) * .01:
        best, source, valid_time = present, "EGL display present", True
    if len(best) < 2:
        return result, set()
    slot, stamps = np.asarray(best).T
    distinct = np.unique(stamps)
    result.update(
        surface_fps=round(len(distinct) * 30 / slots, 4), surface_gap_ms=span_ms(distinct / 1e9),
        present_time_valid=bool(valid_time),
        timestamp_source=source,
        gap_slot=int(slot[np.argmax(np.diff(stamps))]),
        interruptions=display_interruptions(events, slot, stamps, start_slot),
    )
    if len(meta.get("source_epochs", [])) == 1 and len(clock):
        offsets, uncertainty = host_offset(clock, stamps)
        source_for_slot = {int(i): stamp for i, stamp, _, _ in events["r"]}
        delays = [(stamp + offset - source_for_slot[i]) / 1e6 - meta["source_epochs"][0] * 1000
                  for stamp, offset, i in zip(stamps, offsets, slot) if i in source_for_slot]
        result.update(fixture_to_surface_ms=summary(delays), clock_half_rtt_ms=uncertainty,
                      refresh_period_ms=round(1000 / meta["probe"]["refresh"], 2))
    return result, set(slot.tolist())


def device_window(events, start_slot, slots):
    result = {}
    render = events["r"]
    render = render[(render[:, 0] >= start_slot) & (render[:, 0] < start_slot + slots)]
    if not len(render):
        return result
    duration = slots / 30
    times = render[:, 2] / 1e9
    misses = slots - len(np.unique(render[:, 0]))
    result.update(program=len(render), render_ms=summary((render[:, 3] - render[:, 2]) / 1e6),
                  missing_scheduled=misses, missed_pct=round(100 * misses / slots, 5),
                  distinct_texture_fps=round(len(np.unique(render[:, 1])) / duration, 4),
                  repeated_textures=int(np.count_nonzero(np.diff(render[:, 1]) == 0)),
                  max_render_gap_ms=span_ms(times))
    incoming = events["i"]
    incoming = incoming[(incoming[:, 2] >= render[0, 2]) & (incoming[:, 2] <= render[-1, 2])]
    if len(incoming) > 1:
        result["input_rate"] = rate(incoming[:, 0] / 1e6)
        result["input_arrival_rate"] = rate(incoming[:, 2] / 1e9)
        result["max_input_gap_ms"] = span_ms(incoming[:, 2] / 1e9)
        result["input_pts_interval_ms"] = summary(np.diff(incoming[:, 0]) / 1000)
        key_times = incoming[incoming[:, 1] == 1, 0]
        result["input_key_interval_s"] = summary(np.diff(key_times) / 1e6)
        times_by_pts = {pts: t for pts, _, t in incoming}
        result["input_to_decoder_ms"] = summary([(t - times_by_pts[pts])/1e6 for pts, t, _ in events["d"]
                                                  if pts in times_by_pts])
        result["input_to_render_ms"] = summary([(t - times_by_pts[stamp//1000])/1e6 for _, stamp, t, _ in render
                                                if stamp//1000 in times_by_pts])
    audio = events["a"]
    audio = audio[(audio[:, 2] >= render[0, 2]) & (audio[:, 2] <= render[-1, 2])]
    if len(audio) > 1:
        result["source_audio_au_rate"] = rate(audio[:, 0] / 1e6)
        result["source_audio_interval_ms"] = summary(np.diff(audio[:, 0]) / 1000)
    encoded = {round(pts * 30 / 1e6): stamp for pts, stamp, _ in events["e"]}
    result["encode_ms"] = summary([(encoded[slot] - start) / 1e6
                                   for slot, _, start, _ in render if slot in encoded])
    result["slow_latches_ms"] = summary([(end - start) / 1e6 for slot, start, end in events["l"]
                                          if start_slot <= slot < start_slot + slots])
    writes = events.get("n")
    if writes is not None and len(writes):
        selection = writes[(writes[:, 0] >= start_slot) & (writes[:, 0] < start_slot + slots)]
        if len(selection):
            durations = selection[:, 2] - selection[:, 1]
            regular = durations[selection[:, 0] % 30 == 0]
            slow = durations >= 50_000_000
            longest = np.argmax(durations)
            result["publisher_writes"] = {
                "samples": len(regular), "sampled_ms": summary(regular / 1e6),
                "at_least_50_ms": int(np.count_nonzero(slow)),
                "over_one_second": int(np.count_nonzero(durations > 1_000_000_000)),
                "slowest_ms": round(int(durations[longest]) / 1e6, 3) if slow.any() else None,
                "slowest_slot": int(selection[longest, 0]) if slow.any() else None,
            }
    stage = events.get("g")
    if stage is not None and len(stage):
        selection = stage[(stage[:, 0] >= start_slot) & (stage[:, 0] < start_slot + slots)]
        if len(selection):
            regular = selection[selection[:, 0] % 30 == 0]
            durations = selection[:, 1:].sum(axis=1)
            longest = selection[np.argmax(durations)]
            names = ("update_image", "transform", "accounting")
            result["texture_timing"] = {
                "sampled_p95_ms": {key: percent(regular[:, i] / 1e6) for i, key in enumerate(names, 1)},
                "samples": len(regular), "over_8_ms": int(np.count_nonzero(durations > 8_000_000)),
                "longest_recorded_slot": int(longest[0]),
                "longest_recorded_ms": {key: round(int(longest[i]) / 1e6, 3) for i, key in enumerate(names, 1)},
            }
    return result


def window(meta, events, surface, clock, analysis, arrival, left, seconds):
    slots = int(seconds * 30)
    origin = 0
    if analysis and analysis["frames"]:
        origin = int(analysis["ids"][0])
    start_slot = origin + int(30 * left)
    result = {"seconds": seconds, "expected_slots": slots, "device": device_window(events, start_slot, slots)}
    observed = set()
    if meta["preview"]:
        result["preview"], observed = display_window(events, surface, clock, start_slot, slots, meta)
    if not arrival or not analysis or not analysis["frames"]:
        return result
    if "connections" in arrival:
        result["reconnected"] = True
        begin = arrival["v"][0][0] + left
        end = begin + seconds
        video, result["video"] = connection_window(arrival["connections"], "v", begin, end)
        _, result["audio"] = connection_window(arrival["connections"], "a", begin, end)
        pick = np.fromiter((begin <= row[0] < end for row in arrival["v"]), dtype=bool)
    else:
        left_ms = left * 1000
        end_ms = (left + seconds) * 1000
        video = [row for row in arrival["v"] if left_ms <= row[1] < end_ms]
        audio = [row for row in arrival["a"] if left_ms <= row[1] < end_ms]
        result["video"] = packet_summary(video)
        result["audio"] = packet_summary(audio)
        pts = analysis["stamps"]
        pick = (pts >= left) & (pts < left + seconds)
    ids = analysis["ids"][pick]
    if not len(ids):
        return result
    result["receiver_latency"] = receiver_latency(events, clock, ids, video)
    legal = ids[(ids >= start_slot) & (ids < start_slot + slots)]
    valid = len(np.unique(legal))
    result.update(distinct_program=valid, missing_slots=slots - valid,
                  missed_pct=round(100 * (slots - valid) / slots, 5),
                  backward_or_repeated=int(np.count_nonzero(np.diff(ids) <= 0)),
                  media_slots_per_second=round(valid / seconds, 4))
    if len(analysis["sources"]):
        sources = analysis["sources"][pick]
        steps = np.diff(sources) % 512
        result.update(source_id_repeats=int(np.count_nonzero(steps == 0)),
                      source_id_jumps=int(np.count_nonzero(steps > 1)),
                      source_ids_skipped=int(np.sum(np.maximum(steps - 1, 0))),
                      source_unique_fps=round((1 + np.count_nonzero(steps)) / seconds, 4))
        if not result.get("reconnected"):
            result["av"] = flash_tone(analysis["flashes"], analysis["tones"], left, left + seconds)
    if len(analysis["changed"]):
        result["camera_motion_proxy_fps"] = round(int(analysis["changed"][pick].sum()) / seconds, 4)
    states = [s for s in analysis["states"] if pick[s["index"]] and s["slot"] in observed and
              s["qr"] == TEST_CODES[(s["slot"] // 150) % 2] and s["dot"] and s["bar"] and
              s["feed"] == (s["slot"] % 150 < 60)]
    result["matches"] = len(states)
    result["matched_qrs"] = sorted({s["qr"] for s in states})
    result["matched_animations"] = sorted({s["feed"] for s in states})
    if states:
        selected = {int(x) for x in np.linspace(0, len(states) - 1, min(len(states), 5))}
        for item in ("qr", "feed"):
            for value in set(s[item] for s in states):
                if not any(states[i][item] == value for i in selected):
                    selected.add(next(i for i, s in enumerate(states) if s[item] == value))
        result["states"] = [states[i] for i in sorted(selected)]
    return result


def trend_row(left, metrics, first, samples, memory):
    """One aligned, steady five-minute interval. Keep full-run checks across boundaries."""
    def within(t):
        return left <= t < left + metrics["seconds"]

    resource = resource_window([s for s in samples if within(s["hostNs"] / 1e9 - first)],
                               [s for s in memory if within(s["at"])])
    device = metrics.get("device", {})
    video = metrics.get("video", {})
    display = metrics.get("preview", {})
    delay = metrics.get("receiver_latency", {}).get("encode_to_receiver_ms", {})
    return {
        "from_first_media_s": left, "seconds": metrics["seconds"],
        "source_fps": device.get("input_rate"), "texture_fps": device.get("distinct_texture_fps"),
        "arrival_fps": video.get("arrival_rate"), "missed_slots": metrics.get("missing_slots"),
        "max_arrival_gap_ms": video.get("max_arrival_gap_ms"), "max_pts_gap_ms": video.get("max_pts_gap_ms"),
        "arrival_p95_ms": delay.get("p95"), "display_fps": display.get("surface_fps"),
        "display_gap_ms": display.get("surface_gap_ms"), "display_source": display.get("timestamp_source"),
        "flash_tone_max_ms": metrics.get("av", {}).get("max_abs_ms"),
        "cpu_pct": resource["cpu_one_core_pct"], "pss_mib": resource["pss_mib"].get("mean"),
        "graphics_mib": resource["graphics_mib"].get("mean"),
        "thermal_max": max(resource["thermal_levels"], default=None),
        "send_queue_max": resource["queues"]["sendQueue"].get("max"),
    }


def comparison_mode(meta, events, samples, origin, left, seconds):
    """Cross-check the requested B mode against device status and actual TV swaps."""
    begin = int(origin + 30 * left)
    end = begin + int(seconds * 30)
    swaps = events["p"][:, 0]
    submissions = int(np.count_nonzero((swaps >= begin) & (swaps < end)))
    observations = [s["preview"] for s in samples if "preview" in s and
                    left <= s["hostNs"] / 1e9 - meta["first"] < left + seconds]
    changes = sum(value != meta["preview"] for value in observations)
    return {"from_first_media_s": left, "seconds": seconds, "submitted_swaps": submissions,
            "status_samples": len(observations), "unexpected_status": changes,
            "consistent": bool(observations) and not changes and bool(submissions) == meta["preview"]}


def faults(directory, meta, all_arrivals, samples, events):
    actions = json_lines(directory / "actions.jsonl")
    start = meta["first"]
    arrivals = np.array(sorted(row[0] - start for data in all_arrivals for row in data["v"]))
    if not len(arrivals):
        return {}
    result = {"detach_count": sum(e["command"] == "preview" and not e["enabled"] for e in actions),
              "attach_count": sum(e["command"] == "preview" and e["enabled"] for e in actions),
              "settings": any(e["command"] == "settings" and e["enabled"] for e in actions),
              "mute_toggles": sum(e["command"] == "mute" for e in actions),
              "slow_injected": any(e["command"] == "slow" and e["ms"] > 0 for e in actions),
              "rtsp_sessions": meta.get("rtsp_sessions"), "publisher_sessions": len(all_arrivals)}
    cuts = [a for a in actions if a["command"].startswith("interrupt_")]
    before = cuts[0]["at"] if cuts else 80
    result["max_ui_gap_ms"] = span_ms(arrivals[arrivals < before])
    result["ui_frame_rate"] = rate(arrivals[arrivals < before])
    ui_samples = [(s["hostNs"] / 1e9 - start, s) for s in samples]
    result["muted_states"] = sorted({s["muted"] for t, s in ui_samples if 45 < t < 57 and "muted" in s})
    result["settings_visible"] = any(s.get("settingsVisible") for t, s in ui_samples if 45 < t < 57) \
        if any("settingsVisible" in s for s in samples) else None
    result["preview_attachments"] = meta.get("final", {}).get("attachments")
    result["preview_dropped"] = meta.get("final", {}).get("previewDropped", 0)
    result["slow_swaps"] = meta.get("final", {}).get("slowSwaps")
    phases = []
    for event, following in zip(actions, actions[1:]):
        if event["command"] not in ("preview", "settings", "mute", "slow"):
            continue
        left, right = event["at"], following["at"]
        window = [s for t, s in ui_samples if left <= t < right]
        video = arrivals[(arrivals >= left) & (arrivals < right)]
        audio = [row for data in all_arrivals for row in data["a"] if left <= row[0] - start < right]
        stable = [s for s in window if s.get("preview") == event.get("enabled")]
        phases.append({"action": event["command"], "enabled": event.get("enabled"), "ms": event.get("ms"),
                       "at_s": round(left, 2), "receiver_video": len(video), "receiver_audio": len(audio),
                       "observed": bool(stable) if event["command"] == "preview" else None})
    result["ui_phases"] = phases
    result["slow_phase_video_fps"] = rate(arrivals[(arrivals >= 61) & (arrivals < 70)])
    swaps = events["p"]
    delay = (swaps[:, 2] - swaps[:, 1]) / 1e6
    result["swap_ms"] = summary(delay)
    memory = json_lines(directory / "memory.jsonl")
    result["graphics_mib"] = {
        label: summary([s["graphicsKb"]/1024 for s in memory if a <= s["at"] < b and "graphicsKb" in s])
        for label, a, b in (("before", 0, 5), ("cycling", 5, 45), ("reattached", 45, 80))}
    result["recovery"] = []
    for event in cuts:
        after = event["at"] + 4
        future = arrivals[arrivals >= after]
        result["recovery"].append({"test": event["command"],
                                   "outage_at_s": round(event["at"], 2),
                                   "restored_after_s": round(float(future[0] - after), 3) if len(future) else None})
    return result


def analyze_trial(directory):
    meta = json.loads((directory / "run.json").read_text())
    final = meta.get("final", {})
    samples = json_lines(directory / "samples.jsonl")
    observation = directory / "observation.json"
    service = directory / "media_service.json"
    result = {key: meta.get(key) for key in (
        "id", "source", "transport", "preview", "encode", "seconds", "warmup", "startup_seconds",
        "error", "error_location", "receiver_errors", "fixture_errors", "captures", "received", "rtsp_sessions",
        "runtime_rules", "health", "receiver_tcp", "fixture_tcp"
    )}
    snapshots = json_lines(directory / "receiver-tcp.jsonl")
    if snapshots:
        result["receiver_tcp_samples"] = snapshots
    result["observation"] = json.loads(observation.read_text()) if observation.exists() else None
    result["media_service"] = json.loads(service.read_text()) if service.exists() else meta.get("media_service")
    result["components"] = {k: final.get(k) for k in (
        "selectedDecoder", "selectedEncoder", "audioEncoder", "audioDecoder", "decoded", "encoded", "audioInput",
        "audioOutput", "renderer", "gles", "previewWidth", "previewHeight", "codecDiagnostic", "serverWaitLimitNs",
        "rtspAudio", "rtspChannels", "rtspAudioRate", "parameterSets",
        "displayPresentSupported", "presentClockRejected", "latchTimeSupported", "sdp",
        "requestedDecoder", "requestedEncoder",
        "sourceAdjustmentUs", "supervisedUpload", "playoutLeadUs", "wifiHintHeld", "wifiHintReleased",
        "wifiObserver", "wifiObserverRemoved", "wifiScanSignals",
        "sendQueueLimit", "sendQueueHighWater"
    )}
    counters = ("configuredEncoder", "configuredDecoder", "latched", "rendered", "swaps", "sentVideo", "sentAudio",
                "missed", "repeats", "sourceGaps", "decimated", "scheduledDecimation",
                "lateDecode", "staleSlots", "previewDropped",
                "previewSwapErrors", "previewSurfaceErrors", "previewReadyTimeout", "previewReadTimeout",
                "telemetryLost", "publishRetries", "rtspRetries",
                "audioDiscontinuities", "audioOverflow", "publishOverflows", "decoderOverflow", "rtpGaps",
                "incompleteFrames", "repeatedConfig", "connections", "attachments", "monitorDrops", "audioPrerollEvictions",
                "timestampUnavailable", "frameIdUnavailable", "slowSwaps", "activityStops", "adtsUnits")
    result["counters"] = {k: final.get(k, 0) for k in counters}
    result["unexpected"] = {k: final[k] for k in (
        "previewShutdownStalled", "inputShutdownStalled", "previewError", "error", "location") if k in final}
    result["device"] = {k: meta.get("probe", {}).get(k) for k in (
        "model", "device", "api", "build", "abis", "process64", "ramBytes", "network",
        "lowRam", "displayWidth", "displayHeight", "refresh")}
    result["resources"] = resources(directory, meta, samples)
    if samples:
        result["status_rtt_ms"] = summary([s["rttNs"] / 1e6 for s in samples])
        result["status_max_gap_ms"] = span_ms(np.asarray([s["hostNs"] for s in samples]) / 1e9)
    result["segments"] = []
    arrivals, decoded_parts = [], []
    analysis = None
    result["analyzed_all"] = True
    for i, _ in enumerate(meta.get("captures", [])):
        try:
            segment, received, decoded = verify_capture(directory, i, meta)
            result["segments"].append(segment)
            arrivals.append(received)
            decoded_parts.append(decoded)
            if i == 0:
                analysis = decoded
            if not segment["exact_counts"]:
                result["analyzed_all"] = False
        except Exception as exc:
            result["analyzed_all"] = False
            result["decode_error"] = type(exc).__name__
    if meta.get("first") is None:
        return result
    if "end" not in meta:
        result["error"] = meta.get("error") or "Interrupted during measurement"
        # The most recent command midpoint is a lower bound on the recorded
        # interval. An interrupted trial cannot claim the requested duration.
        last = samples[-1]["hostNs"] / 1e9 if samples else meta["first"]
        result["elapsed"] = round(max(0, last - meta["first"]), 3)
    else:
        result["elapsed"] = round(meta["end"] - meta["first"], 3)
    events = read_events(directory)
    result["sender_tcp"] = sender_counters(events)
    result["wifi_timing"] = wifi_timing(samples, [row for batch in arrivals for row in batch["v"]])
    surface = read_surface(directory)
    clock = [(s["monoNs"], s["hostNs"], s["rttNs"]) for s in samples]
    if meta["id"] == "E":
        result["faults"] = faults(directory, meta, arrivals, samples, events)
        return result
    received = arrivals[0] if arrivals else None
    if len(meta.get("captures", [])) > 1:
        if result["analyzed_all"]:
            analysis, received, result["reconnections"] = reconnect_records(decoded_parts, arrivals)
        else:
            # An incomplete decode cannot establish cross-session slot identity.
            analysis = received = None
    args = (meta, events, surface, clock, analysis, received)
    if meta["warmup"]:
        result["warmup_metrics"] = window(*args, 0, meta["warmup"])
    result["steady"] = window(*args, meta["warmup"], meta["seconds"])
    if meta["id"].startswith("B-"):
        origin = int(analysis["ids"][0]) if analysis and analysis["frames"] else 0
        result["steady"]["mode"] = comparison_mode(meta, events, samples, origin, meta["warmup"], meta["seconds"])
        # Preserve a second, fixed window from first media for all three modes.
        # No arbitrary splicing or per-mode shift is allowed in the comparison.
        initial = window(*args, 0, meta["seconds"])
        initial["mode"] = comparison_mode(meta, events, samples, origin, 0, meta["seconds"])
        result["first_600"] = initial
        result["resources"]["first_600"] = resource_window(
            [s for s in samples if 0 <= s["hostNs"] / 1e9 - meta["first"] < meta["seconds"]],
            [m for m in json_lines(directory / "memory.jsonl") if 0 <= m["at"] < meta["seconds"]])
    if analysis and arrivals:
        result["interruptions"] = arrival_interruptions(events, samples, analysis["ids"], received,
                                                       meta["warmup"], meta["seconds"])
    if meta["id"] in ("A", "C", "D"):
        memory = json_lines(directory / "memory.jsonl")
        result["five_minute_trend"] = []
        for offset in range(0, meta["seconds"], 300):
            left = meta["warmup"] + offset
            part = window(*args, left, min(300, meta["seconds"] - offset))
            if meta["id"] == "A" and offset == 0:
                result["five_minutes"] = part
            result["five_minute_trend"].append(trend_row(left, part, meta["first"], samples, memory))
    return result
