"""Private camera + HTML operator preview. No live provider or watcher endpoint."""
from contextlib import ExitStack
from datetime import datetime, timezone
import getpass
import hashlib
import ipaddress
import json
import os
from pathlib import Path
import re
import stat
import sys
import tempfile
import time
from urllib.parse import urlsplit

from camera import require_canary
from canary import stop_session
from device import ROOT, Device, RunError
from lan_rules import SINK_PORT
from profile_g1 import load
from receiver import Receiver
from run_g1 import EVIDENCE, challenge, exclusive, save


OVERLAY = ROOT / ".private/overlay-private.json"
STATUS = ("running", "scene", "source", "rendered", "swaps", "sentVideo", "sentAudio", "connections",
          "rtspRetries", "publishRetries", "overlayReads", "overlayDenied", "overlayDocument", "overlayQr",
          "overlaySynchronized", "overlayCashu", "overlayViewport1080", "overlayScriptErrors",
          "overlayReadErrors", "overlayRestarts", "overlayErrorStage", "overlayPaints", "overlayLatches",
          "overlayPaintMaxMs", "overlayRepeats", "htmlFrames", "missed", "repeats", "thermal", "wifiHintHeld",
          "audioOverlapDrops", "audioDiscontinuities", "audioOverflow", "adtsUnits", "pcmSamples",
          "audioPrerollEvictions", "rtpGaps", "rtspAudioRate", "rtspChannels", "cameraSaved",
          "wifiHintReleased", "wifiObserverRemoved", "error")


def validate_page(page):
    try:
        u = urlsplit(page)
        ip = ipaddress.IPv4Address(u.hostname)
        private = any(ip in ipaddress.ip_network(net) for net in ("10.0.0.0/8", "172.16.0.0/12", "192.168.0.0/16"))
        if (private and u.scheme in ("http", "https") and u.port and
                page == f"{u.scheme}://{ip}:{u.port}/overlay.html"):
            return page
    except (ValueError, TypeError, AttributeError):
        pass
    raise RunError("Use the private IPv4 overlay.html page with an explicit port and no credentials or query")


def page_url(filename=OVERLAY):
    try:
        fd = os.open(filename, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK)
        with os.fdopen(fd) as src:
            info = os.fstat(fd)
            if (not stat.S_ISREG(info.st_mode) or info.st_uid != os.getuid() or
                    info.st_mode & 0o077 or info.st_size > 2048):
                raise RunError("Use an owner-only overlay profile")
            profile = json.load(src)
        if (not isinstance(profile, dict) or profile.get("version") != 1 or
                set(profile) - {"version", "referenceUrl", "enabledInG1"} or profile.get("enabledInG1", False)):
            raise RunError("Invalid private overlay profile")
        return validate_page(profile.get("referenceUrl"))
    except (OSError, ValueError):
        raise RunError("Set the private overlay page with ./tools/shield-poc configure-overlay") from None


def configure_page():
    if not sys.stdin.isatty():
        raise RunError("Use a private interactive terminal")
    if OVERLAY.exists() and input("Replace this laptop's private overlay page? [y/N] ").lower() != "y":
        return
    page = validate_page(getpass.getpass("Private overlay page (hidden): ").strip())
    OVERLAY.parent.mkdir(mode=0o700, exist_ok=True)
    info = OVERLAY.parent.lstat()
    if not stat.S_ISDIR(info.st_mode) or info.st_uid != os.getuid() or info.st_mode & 0o077:
        raise RunError("Use an owner-only directory")
    with tempfile.NamedTemporaryFile("w", dir=OVERLAY.parent, delete=False) as temp:
        json.dump({"version": 1, "referenceUrl": page, "enabledInG1": False}, temp)
    os.replace(temp.name, OVERLAY)


def camera_options(device):
    if device.verified_apk() != require_canary()["apk_sha256"]:
        raise RunError("Installed debug APK changed")
    profile = load()
    return dict(fixture=False, preview=True, width=1920, height=1080, source=profile["host"],
                sourcePort=profile["port"], path=profile["paths"]["12"], user=profile["user"],
                password=profile["password"], overlay=page_url())


def prepare_device(device):
    # Reopening the clean preview shouldn't briefly switch the TV to a
    # synthetic chart. Reuse verification only for the identical installed APK.
    try:
        tested = require_canary()["apk_sha256"]
        if device.verified_apk() == tested:
            return tested
    except RunError:
        pass
    installed = device.install()
    print("Checking the installed APK with disposable credentials", flush=True)
    challenge(device, None, show_fixture=False)
    return installed


def codes_in(image):
    import zxingcpp
    return {hashlib.sha256(code.bytes).hexdigest() for code in
            zxingcpp.read_barcodes(image.copy(), formats=zxingcpp.BarcodeFormat.QRCode)}


def continuous_aac(arrivals):
    # 1024 samples per AAC-LC access unit at 44.1 kHz, in RTMP milliseconds.
    return bool(arrivals) and all(23 <= b[1] - a[1] <= 24 for a, b in zip(arrivals, arrivals[1:]))


def inspect_media(path, header, index, references, sample_file):
    import av
    import numpy as np
    from wire import ffprobe, marker, packet_summary, packets, read_arrivals, yuv, TEST_CODES
    stream = path / f"wire-{index}.flv"
    log = read_arrivals(path / f"arrival-{index}.csv")
    streams = ffprobe(stream)
    errors = packets(stream, log, streams)
    video = next((s for s in streams if s["codec_type"] == "video"), {})
    audio = next((s for s in streams if s["codec_type"] == "audio"), {})
    frames = units = corrupt = strips = checked = ln = cashu = test = changes = 0
    previous = None
    saved = False
    pattern = {hashlib.sha256(code.encode()).hexdigest() for code in TEST_CODES}
    with av.open(str(stream)) as container:
        for st in container.streams:
            st.codec_context.options = {"err_detect": "explode"}
            st.codec_context.thread_count = 3 if st.type == "video" else 1
        for frame in container.decode():
            corrupt += int(frame.is_corrupt)
            if isinstance(frame, av.AudioFrame):
                units += 1
                continue
            frames += 1
            y, _, v = yuv(frame)
            strips += int(marker(v))
            if frames % 30:
                continue
            checked += 1
            center = y[235:900:6, 425:1450:6].astype(np.int16)
            if previous is not None and np.mean(np.abs(center - previous)) > .5:
                changes += 1
            previous = center
            codes = codes_in(y[:510, 1600:])
            matched = bool(codes & references["lightning"])
            ln += int(matched)
            cashu += int(bool(codes & references["cashu"]))
            test += int(bool(codes_in(y[670:1000, 1540:1870]) & pattern))
            if sample_file and not saved and (matched or frames >= 240):
                frame.to_image().save(sample_file, quality=94)
                saved = matched
                if not matched:
                    sample_file = None
    exact = frames == len(log["v"]) == header["video"] and units == len(log["a"]) == header["audio"]
    metadata = all(header.get(k) for k in ("headers_before_media", "metadata", "first_idr", "aac_config", "avc_config"))
    continuous = continuous_aac(log["a"])
    valid = (metadata and not errors and not corrupt and exact and not strips and not test and units > 0 and continuous
             and video.get("width") == 1920 and video.get("height") == 1080 and video.get("codec_name") == "h264"
             and video.get("field_order") == "progressive" and video.get("color_space") == "bt709"
             and audio.get("codec_name") == "aac" and audio.get("profile") == "LC"
             and audio.get("channels") == 2 and audio.get("sample_rate") == "44100")
    return {"index": index, "avc": frames, "aac": units, "metadata_and_headers": metadata,
            "packet_mismatches": errors, "exact_counts": exact, "corrupt": corrupt, "markers": strips,
            "qr_checks": checked, "lightning_matches": ln, "cashu_matches": cashu, "test_codes": test,
            "center_motion_samples": changes, "video": video, "audio": audio,
            "video_timing": packet_summary(log["v"]), "audio_timing": packet_summary(log["a"]),
            "aac_continuous": continuous, "valid_media": bool(valid)}


def summary(s):
    # Never serialize the private configuration, QR values, digests or DOM.
    result = {k: s[k] for k in STATUS if k in s and isinstance(s[k], (bool, int))}
    if s.get("scene") in ("test", "html"):
        result["scene"] = s["scene"]
    if s.get("overlayErrorStage") in ("browser", "renderer", "paint", "timeout"):
        result["overlayErrorStage"] = s["overlayErrorStage"]
    if s.get("error"):
        result["error"] = s["error"] if re.fullmatch(r"[a-zA-Z]+/[a-zA-Z]+", str(s["error"])) else "app error"
    return result


def preview(seconds, verify):
    if not 15 <= seconds <= (300 if verify else 3600):
        raise RunError("Select 15–300 seconds for private verification or 15–3600 for preview")
    os.umask(0o077)
    EVIDENCE.mkdir(mode=0o700, exist_ok=True)
    with exclusive(), tempfile.TemporaryDirectory(dir=ROOT / ".private") as folder:
        directory = Path(folder)
        device = Device()
        installed = prepare_device(device)
        options = camera_options(device)
        options.update(limit=seconds + 25, encode=verify, checkCodes=verify)
        out = EVIDENCE / datetime.now(timezone.utc).strftime("%Y%m%dT%H%M%SZ-html")
        out.mkdir(mode=0o700)
        print("Evidence", out.relative_to(ROOT), flush=True)
        references = {"lightning": set(), "cashu": set()}
        cashu_visible = False
        report = {"apk_sha256": installed, "requested_seconds": seconds, "profile": "camera 12 + HTML",
                  "transport": "private RTMP over ADB" if verify else "TV preview only", "public": False}
        with ExitStack() as stack:
            if verify:
                sink = stack.enter_context(Receiver("127.0.0.1", "127.0.0.1", directory))
                stack.enter_context(device.reverse(SINK_PORT, sink.port))
                options.update(sink="127.0.0.1", sinkPort=SINK_PORT, route=sink.route)
            control = stack.enter_context(device.control())
            if control.call("status")["running"]:
                raise RunError("Another session owns the TV")
            control.call("start", **options)
            start = time.monotonic()
            shown = False
            next_status = 0
            try:
                while time.monotonic() - start < seconds:
                    state = control.call("status")
                    elapsed = time.monotonic() - start
                    for key, values in references.items():
                        digest = state.get(key + "Digest")
                        if isinstance(digest, str) and re.fullmatch("[0-9a-f]{64}", digest):
                            values.add(digest)
                    cashu_visible |= bool(state.get("overlayCashu"))
                    if not shown and state.get("htmlFrames", 0) >= 15:
                        shown = True
                        report["html_start_s"] = round(elapsed, 2)
                        print("Camera and HTML submitted to TV", flush=True)
                    if elapsed >= next_status:
                        print(round(elapsed, 1), summary(state), flush=True)
                        next_status = elapsed + (2 if elapsed < 12 else 15)
                    if not state["running"] or state.get("error"):
                        break
                    time.sleep(.5)
            finally:
                final = stop_session(control)
                report["app"] = summary(final)
                report["elapsed_s"] = round(time.monotonic() - start, 2)
                report["components"] = {k: final[k].get("name") for k in ("selectedDecoder", "selectedEncoder")
                                        if isinstance(final.get(k), dict)}
                save(out / "overlay.json", report)
        good = (shown and not final.get("error") and not final.get("previewError") and
                final.get("scene") == "html" and final.get("swaps", 0) > 0 and not final.get("running"))
        if verify:
            rows = []
            for i, entry in enumerate(sink.captures):
                try:
                    rows.append(inspect_media(directory, entry, i, references,
                                              out / "private-preview.jpg" if not i else None))
                except Exception as error:
                    report["decode_error"] = type(error).__name__
                    good = False
            report.update(segments=rows, cashu_displayed=cashu_visible, receiver_errors=len(sink.errors))
            good = (good and bool(rows) and not sink.errors and all(r["valid_media"] for r in rows)
                    and sum(r["lightning_matches"] for r in rows) >= 3
                    and (not cashu_visible or sum(r["cashu_matches"] for r in rows) >= 3)
                    and sum(r["center_motion_samples"] for r in rows) > 0)
        report["verified"] = bool(good)
        save(out / "overlay.json", report)
        print(json.dumps(report, indent=2), flush=True)
        return int(not good)
