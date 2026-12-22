"""Read-only, sequential inspection of INSTAR tracks without subprocess URLs or raw SDP."""
import hashlib
import json
import os
import statistics
import time
from urllib.parse import quote

from device import APK, ROOT, RunError
from profile_g1 import load


def require_canary():
    try:
        result = json.loads((ROOT / ".private/canary.json").read_text())
    except (OSError, ValueError):
        raise RunError("Run the disposable credential checks before connecting to INSTAR") from None
    if result.get("apk_sha256") != hashlib.sha256(APK.read_bytes()).hexdigest() or not all(
            result.get(field) is True for field in ("positive_detector", "invalid_auth_rejected",
            "valid_auth_decoded", "nested_adts_decoded", "app_log_clean", "apk_clean", "diagnostics_clean",
            "capture_clean")):
        raise RunError("Canary evidence does not match the debug APK")
    return result


def cadence(times):
    steps = [b - a for a, b in zip(times, times[1:])]
    if len(times) < 2 or times[-1] <= times[0]:
        return {}
    return {"count": len(times), "fps": round((len(times) - 1) / (times[-1] - times[0]), 3),
            "interval_median_ms": round(statistics.median(steps) * 1000, 2),
            "interval_max_ms": round(max(steps) * 1000, 2)}


def probe(config, track, seconds=10):
    import av
    import numpy as np
    # Only the in-process libavformat API sees the URI. Its own console logging stays off.
    av.logging.set_level(None)
    user = quote(config["user"], safe="")
    password = quote(config["password"], safe="")
    uri = f"rtsp://{user}:{password}@{config['host']}:{config['port']}{config['paths'][track]}"
    report = {"track": track, "transport": "RTP/RTSP/TCP"}
    stamps = []
    keys = []
    light = []
    try:
        with av.open(uri, format="rtsp", options={"rtsp_transport": "tcp", "allowed_media_types": "video+audio",
                                                "analyzeduration": "1500000", "probesize": "3000000"},
                     timeout=(8, 6)) as stream:
            video = stream.streams.video[0]
            desc = video.codec_context
            report.update(video=desc.name, width=desc.width, height=desc.height, profile=desc.profile,
                          rtp_clock=video.time_base.denominator, sdp_config_bytes=len(desc.extradata or b""))
            if stream.streams.audio:
                audio = stream.streams.audio[0].codec_context
                report.update(audio=audio.name, audio_hz=audio.sample_rate, channels=audio.channels)
            else:
                report["audio"] = "absent"
            start = time.monotonic()
            frames = 0
            audio_packets = 0
            for packet in stream.demux():
                if time.monotonic() - start > seconds + 5:
                    break
                if packet.stream.type == "audio" and packet.size:
                    audio_packets += 1
                if packet.stream.index != video.index:
                    continue
                for frame in packet.decode():
                    if frame.pts is None:
                        continue
                    stamps.append(frame.time)
                    if frame.key_frame:
                        keys.append(frame.time)
                    if frames % 10 == 0:
                        plane = frame.planes[0]
                        y = np.ndarray((frame.height, frame.width), dtype="u1", buffer=plane,
                                       strides=(plane.line_size, 1))
                        light.append(float(y[::32, ::32].mean()))
                    frames += 1
                    report.update(width=frame.width, height=frame.height)
                if len(stamps) > 1 and stamps[-1] - stamps[0] >= seconds:
                    break
            report.update(cadence(stamps))
            report["sample_seconds"] = round(stamps[-1] - stamps[0], 3) if stamps else 0
            report["key_intervals_s"] = [round(b - a, 3) for a, b in zip(keys, keys[1:])][:20]
            report["audio_packets"] = audio_packets
            report["sample_mean_luma_range"] = [round(min(light), 1), round(max(light), 1)] if light else None
            if len(stamps) < 3:
                report["error"] = "No decodable frames"
    except Exception as exc:
        # AVError and tracebacks may embed a URI. Report the exception class only.
        report["error"] = type(exc).__name__
    return report


def inspect_tracks():
    require_canary()
    config = load()
    summaries = []
    for track in ("12", "11", "13"):
        if summaries:
            time.sleep(2)
        summary = probe(config, track)
        summaries.append(summary)
        if "error" in summary and summary["error"] in (
            "HTTPUnauthorizedError", "HTTPForbiddenError", "TimeoutError", "ExitError", "ConnectionRefusedError"
        ):
            break
    return summaries


if __name__ == "__main__":
    os.umask(0o077)
    summaries = inspect_tracks()
    (ROOT / ".private/tracks.json").write_text(json.dumps(summaries, indent=2))
    print(json.dumps(summaries, indent=2))
