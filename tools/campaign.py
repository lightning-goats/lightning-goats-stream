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
             "| Source | Input | G1 decision |", "|---|---|---|"]
    for key, track in (("C", "12"), ("D", "11")):
        source = rows.get(key, {}).get("source", {})
        size = f"{source['width']}×{source['height']}" if source.get("width") else "unknown"
        profile["profiles"][track] = {"source": source, "decision": decisions[key]}
        lines.append(f"| {key} · track {track} | {size} | **{decisions[key]}** |")
    lines += ["", "Each profile decision requires A, the three B intervals, E and the relevant camera "
              "interval on the same APK and transport. A missing interval cannot qualify a profile.",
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
