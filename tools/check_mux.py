"""Isolate GL/AVC timing by muxing a short *synthetic*, video-only clip in app storage."""
from datetime import datetime, timezone
import hashlib
import os
from pathlib import Path
import tempfile

from canary import stop_session
from device import APK, PACKAGE, ROOT, Device, RunError
from fixture import Clip, Fixture
from run_g1 import EVIDENCE, SOURCE_PORT, exclusive, observe, save
from wire import decoded, ffprobe, span_ms


def diagnose():
    os.umask(0o077)
    (ROOT / ".private").mkdir(mode=0o700, exist_ok=True)
    EVIDENCE.mkdir(mode=0o700, exist_ok=True)
    with exclusive():
        device = Device()
        device.install()
        clip = Clip()
        now = datetime.now(timezone.utc)
        out = EVIDENCE / now.strftime("%Y%m%dT%H%M%SZ-local-mux")
        out.mkdir(mode=0o700)
        meta = {"id": "local-mux", "seconds": 75, "warmup": 10, "preview": True,
                "source": {"track": "fixture"}, "transport": "ADB reverse input, local video-only MP4",
                "apk_sha256": hashlib.sha256(APK.read_bytes()).hexdigest()}
        with tempfile.TemporaryDirectory(dir=ROOT / ".private") as temp:
            sample = Path(temp) / "synthetic.mp4"
            with Fixture("127.0.0.1", "127.0.0.1", clip) as fixture, device.reverse(SOURCE_PORT, fixture.port), \
                    device.control() as control:
                control.call("discardFixture")
                try:
                    control.call("start", fixture=True, encode=True, localMux=True, preview=True, limit=120)
                    try:
                        observe(device, control, out, meta, fixture, None)
                    finally:
                        last = stop_session(control)
                        last.pop("events", None)
                        meta["final"] = last
                    if meta.get("error") or last.get("error"):
                        save(out / "run.json", meta)
                        raise RunError("Local MediaMuxer diagnostic stopped")
                    media = device.adb("exec-out", "run-as", PACKAGE, "cat", "no_backup/smoke.mp4", timeout=120)
                    if len(media) > 90_000_000 or media[4:8] != b"ftyp":
                        raise RunError("Cannot collect scoped synthetic mux output")
                    sample.write_bytes(media)
                finally:
                    control.call("discardFixture")
                    meta["fixture_file_removed"] = True
                save(out / "run.json", meta)
            streams = ffprobe(sample)
            if len(streams) != 1 or streams[0]["codec_name"] != "h264":
                raise RunError("Unexpected mux format")
            video = decoded(sample, fixture=True)
            duration = float(video["stamps"][-1] - video["stamps"][0])
            report = {"diagnostic_only": True, "transport": meta["transport"], "apk_sha256": meta["apk_sha256"],
                      "duration": round(duration, 3), "decoded_video": video["frames"], "corrupt": video["corrupt"],
                      "fps": round((video["frames"] - 1) / duration, 4), "markers": video["markers"],
                      "max_gap_ms": span_ms(video["stamps"]), "missed": last.get("missed", 0),
                      "repeats": last.get("repeats", 0), "swaps": last.get("swaps"),
                      "time_base": streams[0]["time_base"], "width": streams[0]["width"], "height": streams[0]["height"],
                      "codes": sorted({s["qr"] for s in video["states"]}),
                      "component": last["selectedEncoder"]["name"], "fixture_file_removed": True}
            save(out / "diagnostic.json", report)
            return report
