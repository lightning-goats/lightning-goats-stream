"""Join the latest matching direct-LAN A–E evidence without mixing APKs or transports."""
import json

from device import RunError
from reporting import text_value
from run_g1 import EVIDENCE, save


def finished_runs(root=EVIDENCE):
    completed = []
    for filename in root.glob("*/report.json"):
        session = json.loads(filename.read_text())
        if session.get("finished"):
            completed.append((session["finished"], filename.parent, session))
    return sorted(completed, key=lambda item: item[0], reverse=True)


def match(completed):
    newest = completed[0][2]
    apk = newest.get("apk_sha256")
    if not apk or newest.get("suite") not in ("qualification", "baseline"):
        return {}
    sessions = {}
    for _, directory, result in completed:
        if (result.get("transport") == newest["transport"] and result.get("apk_sha256") == apk
                and result["suite"] in ("qualification", "baseline")):
            sessions.setdefault(result["suite"], (directory, result))
    return sessions


def decide(rows, camera):
    required = ("A", "B-preview", "B-encode", "B-both", "E", camera)
    states = {key: rows.get(key, {}).get("decision", "UNVERIFIED") for key in required}
    if "FAIL" in states.values():
        return "FAIL"
    if "UNVERIFIED" in states.values():
        return "UNVERIFIED"
    if "CONDITIONAL" in states.values():
        return "CONDITIONAL"
    return "PASS"


def receiver_view(row):
    """Use only the receiver's first probed segment for its format, even on a failed run."""
    segments = row.get("segments", [])
    metrics = row.get("steady", {})
    if not segments:
        return {}
    first = segments[0]
    video = first.get("video", {})
    audio = first.get("audio", {})
    return {
        "first_segment_video": {k: video.get(k) for k in
                                ("codec_name", "profile", "width", "height", "field_order", "has_b_frames",
                                 "color_space", "color_range", "color_transfer", "color_primaries")},
        "first_segment_audio": {k: audio.get(k) for k in ("codec_name", "profile", "channels", "sample_rate")},
        "steady_video_kbps": metrics.get("video", {}).get("kbps"),
        "steady_audio_kbps": metrics.get("audio", {}).get("kbps"),
        "key_median_s": metrics.get("video", {}).get("key_median_s"),
        "key_max_s": metrics.get("video", {}).get("key_max_s"),
        "max_arrival_gap_ms": metrics.get("video", {}).get("max_arrival_gap_ms"),
        "distinct_texture_fps": metrics.get("device", {}).get("distinct_texture_fps"),
        "matched_preview_states": metrics.get("matches"),
        "matched_test_codes": metrics.get("matched_qrs", []),
        "decoded_video": sum(s["decoded_video"] for s in segments),
        "decoded_audio": sum(s["decoded_audio"] for s in segments),
        "packet_mismatches": sum(s["packet_mismatches"] for s in segments),
        "markers": sum(s["markers"] for s in segments),
    }


def dimensions(data):
    return f"{data['width']}×{data['height']}" if data.get("width") and data.get("height") else "unknown"


def aggregate(sessions):
    rows, evidence = {}, {}
    for suite, (directory, result) in sessions.items():
        evidence[suite] = directory.name
        rows.update({t["id"]: t for t in result["trials"]})
    result = next(iter(sessions.values()))[1]
    decisions = {key: decide(rows, key) for key in ("C", "D")}
    profile = {"apk_sha256": result["apk_sha256"], "transport": result["transport"],
               "runs": evidence, "profiles": {}, "trials": {}}
    lines = ["# G1 · Profile decisions", "", f"Debug APK SHA-256 `{result['apk_sha256']}`",
             "", f"Transport {result['transport']}. Both profiles target 1920×1080 progressive, 30 fps, "
             "AVC at 3 Mb/s and 44.1 kHz AAC-LC stereo at 128 kb/s.", "",
             "| Source | Input | TV buffer | Fedora received | Camera trial | G1 decision |",
             "|---|---|---|---|---|---|"]
    for key, track in (("C", "12"), ("D", "11")):
        row = rows.get(key, {})
        source = row.get("source", {})
        hardware = row.get("components", {})
        tv = {"width": hardware.get("previewWidth"), "height": hardware.get("previewHeight")}
        received = receiver_view(row)
        wire = received.get("first_segment_video", {})
        measured = row.get("decision", "UNVERIFIED")
        profile["profiles"][track] = {"source": source, "decision": decisions[key], "tv_buffer": tv,
                                      "camera_trial": measured, "receiver": received}
        lines.append(f"| {key} · track {track} | {dimensions(source)} | {dimensions(tv)} | "
                     f"{dimensions(wire)} | {measured} | **{decisions[key]}** |")
    lines += ["", "Each profile decision requires A, the three B intervals, E and the relevant camera "
              "interval on the same APK and transport. A missing interval cannot qualify a profile."]
    for _, session in sessions.values():
        for restart in session.get("resumed", []):
            profile.setdefault("resumed", []).append(restart)
            lines += ["", f"**Collection restart · {restart['trial']}**  {restart['reason']}"]
    lines += ["", "## Independent camera measurements", "",
              "Formats come from the first received segment. Rates and key intervals exclude warm-up. "
              "Decode totals and packet checks include every segment and the warm-up.", "",
              "| Track | Video | kb/s | Audio | kb/s | Median / max key interval (s) | Max arrival gap (ms) | "
              "Decoded AVC / AAC | Packet mismatches | Matched TV states |",
              "|---|---|---:|---|---:|---:|---:|---:|---:|---:|"]
    for track, item in profile["profiles"].items():
        data = item["receiver"]
        v, a = data.get("first_segment_video", {}), data.get("first_segment_audio", {})
        video = " ".join(str(v[k]) for k in ("codec_name", "profile", "field_order", "color_space") if v.get(k))
        audio = (f"{a['codec_name']} {a.get('profile')}, {a.get('sample_rate')} Hz, "
                 f"{a.get('channels')} ch") if a.get("codec_name") else "unknown"
        def metric(k):
            return text_value(data.get(k))

        values = [track, video or "unknown", metric("steady_video_kbps"), audio, metric("steady_audio_kbps"),
                  metric("key_median_s") + " / " + metric("key_max_s"), metric("max_arrival_gap_ms"),
                  metric("decoded_video") + " / " + metric("decoded_audio"), metric("packet_mismatches"),
                  metric("matched_preview_states")]
        lines.append("| " + " | ".join(values) + " |")
    lines += ["", "## Trial results",
              "", "| Run | Result | Receiver fps | Missing % | TV updates/s | TV max gap ms | AVC frames | TV markers |",
              "|---|---|---:|---:|---:|---:|---:|---:|"]
    for key in ("A", "B-preview", "B-encode", "B-both", "C", "D", "E"):
        row = rows.get(key, {})
        w = row.get("steady", {})
        p = w.get("preview", {})
        fragments = row.get("segments", [])
        decoded = sum(t["decoded_video"] for t in fragments) if fragments else None
        markers = sum(t["markers"] for t in fragments) if fragments else None
        info = {"decision": row.get("decision", "UNVERIFIED"), "fps": w.get("video", {}).get("arrival_rate"),
                "missed_pct": w.get("missed_pct", w.get("device", {}).get("missed_pct")),
                "preview_fps": p.get("surface_fps"), "preview_gap_ms": p.get("surface_gap_ms"),
                "decoded": decoded, "markers": markers}
        cells = ["—" if val is None else text_value(val) for val in info.values()]
        lines.append("| " + key + " | " + " | ".join(cells) + " |")
        profile["trials"][key] = dict(info, failures=row.get("failures", []),
                                      missing=row.get("missing", []), limits=row.get("limits", []))
    lines.append("")
    for key, info in profile["trials"].items():
        reasons = info["failures"] + info["missing"] + info["limits"]
        if reasons:
            lines.append(f"- {key} · " + ". ".join(reasons) + ".")
    lines += ["", "## Private evidence", ""]
    for suite, directory in evidence.items():
        lines.append(f"- [{suite} measurements]({directory}/report.md) · [redacted JSON]({directory}/report.json)")
    lines += ["", "The decision covers the private laboratory workload. Public delivery, TV-off behavior, "
              "the production mute policy and relay integration remain outside G1."]
    return profile, "\n".join(lines) + "\n"


def latest(root=EVIDENCE):
    completed = finished_runs(root)
    if not completed:
        raise RunError("No completed reports yet")
    summary = (completed[0][1] / "report.md").read_text()
    sessions = match(completed)
    if len(sessions) == 2:
        profile, combined = aggregate(sessions)
        save(root / "g1-decision.json", profile)
        (root / "g1-decision.md").write_text(combined)
        summary = combined + "\n" + summary
    return summary
