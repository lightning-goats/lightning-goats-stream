"""Independent packet and decoded-pixel evidence for unmodified RTMP payloads."""
import csv
import json
import statistics
import subprocess

import av
import numpy as np
import zxingcpp

TEST_CODES = ("SHIELD-G1-A", "SHIELD-G1-B")
BIT_WEIGHTS = 1 << np.arange(20)
MARKER_X = np.array([[width * (2 * i + 1) // 4 for i in range(4)]
                     for width in range(24, 145, 4)])
MARKER_Y = np.array([width // 4 for width in range(24, 145, 4)])[:, None]


def ffprobe(path):
    fields = ("index,codec_name,profile,codec_type,sample_rate,channels,color_space,color_range,"
              "color_primaries,color_transfer,field_order,width,height,has_b_frames,time_base")
    result = subprocess.run(["ffprobe", "-v", "error", "-show_entries", "stream=" + fields,
                             "-of", "json", str(path)], capture_output=True, timeout=30, check=True)
    return json.loads(result.stdout)["streams"]


def packets(path, arrival, streams):
    """Cross-check every ffprobe packet against the pre-FLV monotonic arrival log."""
    names = {s["index"]: s["codec_type"][0] for s in streams}
    if any(s["time_base"] != "1/1000" for s in streams):
        raise ValueError("Unexpected FLV time base")
    args = ["ffprobe", "-v", "error", "-show_entries", "packet=stream_index,pts,dts,size,flags",
            "-of", "csv=p=0", str(path)]
    errors = 0
    previous = {}
    counts = {"v": 0, "a": 0}
    with subprocess.Popen(args, stdout=subprocess.PIPE, stderr=subprocess.DEVNULL, text=True) as probe:
        for line in csv.reader(probe.stdout):
            if len(line) < 5:
                continue
            index, pts, dts, size = map(int, line[:4])
            key = "K" in line[4]
            kind = names[index]
            rows = arrival[kind]
            i = counts[kind]
            counts[kind] += 1
            if i >= len(rows):
                errors += 1
                continue
            _, ms, length, flag = rows[i]
            if pts != dts or dts <= previous.get(kind, -1) or dts != ms:
                errors += 1
            if length != size + (5 if kind == "v" else 2) or (kind == "v" and bool(flag) != key):
                errors += 1
            previous[kind] = dts
        if probe.wait() != 0:
            errors += 1
    errors += sum(abs(len(arrival[k]) - counts[k]) for k in counts)
    return errors


def read_arrivals(path):
    rows = {"v": [], "a": []}
    with path.open() as fp:
        for stamp, kind, ms, length, key in list_headerless(fp):
            rows[kind].append((int(stamp) / 1e9, int(ms), int(length), int(key)))
    return rows


def list_headerless(fp):
    rows = csv.reader(fp)
    next(rows)
    return rows


def percent(values, q=95):
    return round(float(np.percentile(values, q)), 3) if len(values) else None


def span_ms(times):
    return round(float(np.max(np.diff(times))) * 1000, 2) if len(times) > 1 else None


def packet_summary(rows):
    if len(rows) < 2:
        return {"packets": len(rows)}
    actual, millis, sizes, flags = np.asarray(rows).T
    duration = (millis[-1] - millis[0]) / 1000
    if duration <= 0:
        return {"packets": len(rows), "illegal_duration": True}
    keys = millis[flags == 1]
    intervals = np.diff(keys) / 1000
    # Delay is relative to the first measured arrival; sender and receiver need no shared clock.
    delay = (actual - actual[0]) * 1000 - (millis - millis[0])
    window = min(1800, max(1, len(delay) // 5))
    trend = np.median(delay[-window:]) - np.median(delay[:window])
    summary = {
        "packets": len(rows), "duration_s": round(float(duration), 3),
        "first_ms": int(millis[0]), "last_ms": int(millis[-1]),
        "media_rate": round((len(rows) - 1) / float(duration), 4),
        "arrival_rate": round((len(rows) - 1) / max(.001, float(actual[-1] - actual[0])), 4),
        "kbps": round(float(np.sum(sizes[1:])) * 8 / duration / 1000, 2),
        "max_arrival_gap_ms": span_ms(actual), "max_pts_gap_ms": span_ms(millis / 1000),
        "arrival_delay_change_ms": round(float(trend), 2),
        "arrival_delay_p95_ms": percent(delay - np.median(delay[:window])),
        "nonincreasing": int(np.count_nonzero(np.diff(millis) <= 0)),
    }
    if len(keys):
        summary.update(key_count=len(keys), key_median_s=percent(intervals, 50),
                       key_max_s=percent(intervals, 100),
                       longest_without_key_s=round(float(max(np.diff(np.r_[millis[0], keys, millis[-1]]))) / 1000, 3))
    return summary


def yuv(frame):
    if frame.format.name not in ("yuv420p", "yuvj420p"):
        frame = frame.reformat(format="yuv420p")
    return tuple(np.ndarray((p.height, p.width), dtype=np.uint8, buffer=p,
                            strides=(p.line_size, 1)) for p in frame.planes)


def marker(v):
    # The four TV-only magenta/cyan blocks have alternating high and low Cr.
    # A monochrome bit strip occupies this entire region in the actual program.
    if v[4, 4] < 175:
        return False
    # Check the full signature at two different heights. A source pattern just
    # below the counter must not be classified as the TV's four solid tiles.
    matches = np.ones(len(MARKER_X), dtype=bool)
    for y in (4, MARKER_Y):
        samples = v[y, MARKER_X]
        matches &= ((samples[:, 0] > 175) & (samples[:, 1] < 80) &
                    (samples[:, 2] > 175) & (samples[:, 3] < 80))
    return bool(np.any(matches))


def decode_qr(y):
    region = y[670:1000, 1540:1870].copy()
    results = zxingcpp.read_barcodes(region, formats=zxingcpp.BarcodeFormat.QRCode)
    # Only synthetic text is eligible for an evidence bundle.
    for result in results:
        if result.text in TEST_CODES:
            return result.text
    return "unreadable"


def decoded(path, *, fixture, sample_dir=None, sample_count=5, expected_frames=0):
    """Inspect every decoded video frame and audio access unit with no pixel capture on Android."""
    stamps, ids, sources, changed, flashes, tones, states = [], [], [], [], [], [], []
    markers = motion = progress = feed = corrupt = 0
    audio_count = 0
    last_light = last_sound = -10.0
    previous = None
    detail, spatial, brightness = [], [], []
    exact_repeats = 0
    zero_samples = 0
    peak_amplitude = 0.0
    shots = set(int(i) for i in np.linspace(0, max(0, expected_frames - 1), sample_count + 2)[1:-1])
    with av.open(str(path)) as container:
        for stream in container.streams:
            stream.codec_context.options = {"err_detect": "explode"}
            stream.codec_context.thread_count = 3 if stream.type == "video" else 1
        for frame in container.decode():
            if frame.is_corrupt:
                corrupt += 1
            if isinstance(frame, av.AudioFrame):
                audio_count += 1
                first_channel = np.abs(frame.to_ndarray()[0])
                peak = float(np.max(first_channel))
                peak_amplitude = max(peak_amplitude, peak)
                zero_samples += int(peak < .0001)
                if fixture:
                    active = first_channel > .12
                    if active.any():
                        if frame.time - last_sound > .5:
                            tones.append(float(frame.time + np.argmax(active) / frame.sample_rate))
                        last_sound = frame.time
                continue
            if frame.width != 1920 or frame.height != 1080:
                raise ValueError("Unexpected program dimensions")
            y, u, v = yuv(frame)
            i = len(ids)
            stamps.append(frame.time)
            markers += int(marker(v))
            slot = int(np.dot(y[26, 18:720:36] > 128, BIT_WEIGHTS))
            ids.append(slot)
            phase = slot % 150
            feed_x = (786 + 3 * min(phase, 60)) // 2
            dot_x = (120 + (slot % 180) * 7) // 2
            motion_ok = bool(u[292, dot_x] < 92 and v[292, dot_x] > 136)
            motion += int(motion_ok)
            pos = round(1920 * phase / 150)
            bar_ok = ((pos < 12 or y[1062, pos - 10] > 115) and
                      (pos + 10 >= 1920 or y[1062, pos + 10] < 90))
            progress += int(bar_ok)
            feed_on = bool(v[46, feed_x] < 95)
            feed += int(feed_on == (phase < 60))
            if fixture:
                source = int(np.dot(y[270, 130:526:46] > 128, BIT_WEIGHTS[:9]))
                sources.append(source)
                if y[392, 165] > 195:
                    if frame.time - last_light > .5:
                        flashes.append(frame.time)
                    last_light = frame.time
            else:
                # Independent motion proxy on a camera-only rectangle, away from all graphics.
                roi = y[310:540:8, 400:1500:8].astype(np.int16)
                if previous is not None and np.array_equal(previous, roi):
                    exact_repeats += 1
                changed.append(previous is None or float(np.mean(np.abs(roi - previous))) > 1.0)
                previous = roi
                if i % 60 == 0:
                    # A no-reference spatial detail indicator. Never interpret it
                    # as a direct quality score across different camera scenes.
                    raw = y[312:536, 400:1496].astype(np.int16)
                    brightness.append(float(np.mean(raw)))
                    spatial.append(float(np.std(raw)))
                    edge = np.abs(np.diff(raw, axis=1))
                    detail.append(float(np.mean(edge)))
            if i % 63 == 0 or i in shots or i in (33, 171):
                qr = decode_qr(y)
                states.append({"index": i, "slot": slot, "qr": qr, "feed": feed_on,
                               "dot": motion_ok, "bar": bool(bar_ok)})
                if i in shots and sample_dir:
                    frame.to_image().save(sample_dir / f"sample-{slot}.jpg", quality=92)
    return dict(frames=len(ids), audio=audio_count, corrupt=corrupt, markers=markers,
                silent_audio_units=zero_samples, peak_amplitude=round(peak_amplitude, 4),
                roi_identical=exact_repeats, luma_samples=len(brightness),
                luma_levels=[percent(brightness, q) for q in (5, 50, 95)] if brightness else None,
                luma_contrast_median=percent(spatial, 50), luma_edge_median=percent(detail, 50),
                motion=motion, progress=progress, feed=feed, flashes=flashes, tones=tones, states=states,
                ids=np.asarray(ids, dtype=np.int64), sources=np.asarray(sources, dtype=np.int64),
                changed=np.asarray(changed, dtype=bool), stamps=np.asarray(stamps))


def flash_tone(flashes, tones, start, end):
    if not tones or not flashes:
        return {"pairs": 0}
    values = []
    for flash in flashes:
        if flash < start or flash >= end - .15:
            continue
        nearest = min(tones, key=lambda t: abs(t - flash))
        values.append((flash, (nearest - flash) * 1000))
    if not values:
        return {"pairs": 0}
    offsets = [v[1] for v in values]
    mid = min(values, key=lambda pair: abs(pair[0] - (start + end) / 2))
    # Report when the three synchronization references were actually seen.
    # A brief burst of pairs at startup cannot cover a 30-minute interval.
    anchors = (values[0][0], mid[0], values[-1][0])
    references = (start, (start + end) / 2, end)
    return {"pairs": len(values), "flash_times_s": [round(t - start, 3) for t in anchors],
            "start_middle_end": len(set(anchors)) == 3 and all(
                abs(t - reference) <= 2 * 128 / 30 for t, reference in zip(anchors, references)),
            "first_ms": round(values[0][1], 2),
            "middle_ms": round(mid[1], 2), "last_ms": round(values[-1][1], 2),
            "max_abs_ms": round(max(map(abs, offsets)), 2), "change_ms": round(abs(offsets[-1] - offsets[0]), 2),
            "range_ms": round(max(offsets) - min(offsets), 2),
            "median_ms": round(statistics.median(offsets), 2)}


def verify_capture(directory, index, meta):
    path = directory / f"wire-{index}.flv"
    arrival = read_arrivals(directory / f"arrival-{index}.csv")
    streams = ffprobe(path)
    errors = packets(path, arrival, streams)
    analysis = decoded(path, fixture=meta["source"]["track"] == "fixture",
                       sample_dir=directory if index == 0 else None, expected_frames=len(arrival["v"]))
    video = next((s for s in streams if s["codec_type"] == "video"), {})
    audio = next((s for s in streams if s["codec_type"] == "audio"), {})
    result = {"index": index, "video": video, "audio": audio, "packet_mismatches": errors,
              "video_packets": packet_summary(arrival["v"]), "audio_packets": packet_summary(arrival["a"]),
              "decoded_video": analysis["frames"], "decoded_audio": analysis["audio"],
              "corrupt": analysis["corrupt"], "markers": analysis["markers"],
              "dots": analysis["motion"], "bars": analysis["progress"], "feed_states": analysis["feed"],
              "exact_counts": len(arrival["v"]) == analysis["frames"] and len(arrival["a"]) == analysis["audio"],
              "qr_values": sorted({s["qr"] for s in analysis["states"]}),
              "qr_mismatches": sum(s["qr"] != TEST_CODES[(s["slot"] // 150) % 2] for s in analysis["states"])}
    result.update({k: analysis[k] for k in ("silent_audio_units", "peak_amplitude")})
    if analysis["luma_samples"]:
        result.update({k: analysis[k] for k in ("roi_identical", "luma_samples", "luma_levels",
                                                "luma_contrast_median", "luma_edge_median")})
    if len(arrival["v"]) > 0:
        result["first_arrival"] = arrival["v"][0][0]
        result["last_arrival"] = arrival["v"][-1][0]
    return result, arrival, analysis
