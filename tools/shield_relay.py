"""ADB pairing and isolated dual-output checks. No ADB command to go live."""
from concurrent.futures import ThreadPoolExecutor
from contextlib import ExitStack
from datetime import datetime, timezone
from functools import partial
import base64
import getpass
import hashlib
import json
import os
from pathlib import Path
import queue
import re
import shutil
import ssl
import subprocess
import sys
import tempfile
import threading
import time

from canary import apk_clean, contains, stop_session, variants
from controls import pause_saved_preview, saved_preview, wait
from device import Device, ROOT, PACKAGE, RunError
from fixture import Clip, Fixture
from lan_rules import SOURCE_PORT
from overlay_preview import camera_options, prepare_device, summary
from relay.passage import Passage
from relay.publisher import LOOPBACK
from relay.security import (PORT, enrollment_code, load_json, local_address, serve_enrollment)
from run_g1 import exclusive, save, EVIDENCE

IDENTITY = ROOT / ".private/relay-public.json"


def wait_for_validity(device, identity):
    """Wait for a newly generated certificate. Never change time or bypass TLS."""
    fields = subprocess.run(["openssl", "x509", "-inform", "DER", "-dates", "-noout"],
                            input=base64.b64decode(identity["cert"], validate=True),
                            capture_output=True, timeout=4, check=True).stdout.decode("ascii").splitlines()
    start, end = (ssl.cert_time_to_seconds(line.split("=", 1)[1]) for line in fields)
    until = time.monotonic() + 15
    while time.monotonic() < until:
        now = int(device.shell("date", "+%s"))
        if start <= now < end:
            return
        if now >= end or start - now > 15:
            break
        time.sleep(.5)
    raise RunError("Certificate outside the Shield clock's validity interval. Check clock and certificate dates")


def relay_identity(via, path=IDENTITY):
    public = load_json(path)
    if (set(public) != {"version", "address", "port", "cert"} or type(public["version"]) is not int
            or public["version"] != 1 or public["port"] != PORT or type(public["port"]) is not int
            or not isinstance(public["cert"], str) or via == public["address"]):
        raise ValueError("Unexpected public identity")
    local_address(public["address"], lab=False)
    local_address(via, lab=False)
    cert = base64.b64decode(public["cert"], validate=True)
    if not 200 <= len(cert) <= 2048:
        raise ValueError("Invalid relay certificate")
    fingerprint = hashlib.sha256(cert).hexdigest()[:16]
    return {**public, "via": via}, " ".join(fingerprint[i:i + 4] for i in range(0, 16, 4))


def pair():
    """Private local terminal only. The credential is generated on the Shield."""
    if not sys.stdin.isatty() or not sys.stdout.isatty():
        raise RunError("Pair from a private interactive terminal")
    with exclusive():
        device = Device()
        device.verified_apk()
        try:
            identity, display = relay_identity(getpass.getpass("HOME LAN IPv4 (hidden)  ").strip())
        except (ValueError, OSError, TypeError):
            raise RunError("Supply the owner-only public relay identity and HOME address from the runbook") from None
        print("Relay certificate fingerprint", display)
        wait_for_validity(device, identity)
        if input("Does this match your verified copy from LG1? [y/N] ").lower() != "y":
            return 1
        with device.control() as control:
            state = control.call("status")
            if state["running"] or state.get("pairing"):
                raise RunError("Stop the current session before pairing")
            code = getpass.getpass("One-use code from LG1 (hidden)  ").strip()
            if not re.fullmatch("[0-9]{6}", code):
                raise RunError("A six-digit one-time code is required")
            control.call("pairRelay", identity=identity, code=code)
            print("Match the fingerprint and confirm on the TV. The broadcast stays off.", flush=True)
            result = wait(control, lambda s: not s["pairing"], 120)
            if result["pairResult"] != "paired" or not result["relaySaved"] or result["running"]:
                raise RunError("Pairing declined or unavailable. Check LG1 and revoke any incomplete pairing")
            print("Paired. No broadcast started.")
    return 0


def enroll(device, control, root, identity):
    """Exercise the same TLS enrollment through an opaque HOME stand-in.
    Laboratory grants cannot be written to the app's persistent vault.
    """
    wait_for_validity(device, identity)
    code = enrollment_code()
    ready = queue.Queue(maxsize=1)
    stop = threading.Event()
    with ThreadPoolExecutor(max_workers=1) as executor:
        future = executor.submit(serve_enrollment, root, LOOPBACK, LOOPBACK, code,
                                 lab=True, port=0, ready=ready.put, cancelled=stop)
        try:
            port = ready.get(timeout=6)
            with Passage(LOOPBACK, LOOPBACK, LOOPBACK, LOOPBACK, lab=True, destination=port) as link, \
                    device.reverse(PORT, link.port):
                control.call("pairTest", identity=identity, code=code)
                result = wait(control, lambda s: not s["pairing"], 12)
                if result["pairResult"] != "enrolled" or not future.result(timeout=5):
                    raise RunError("Private test enrollment failed")
        finally:
            stop.set()
    return load_json(root / "publisher.json")["sha256"]


def clean(data, verifier, patterns):
    if contains(data, patterns):
        return False
    # No need to know, store or return the device-generated disposable token.
    return all(hashlib.sha256(found.group()).hexdigest() != verifier
               for found in re.finditer(rb"[a-f0-9]{64}", data))


def privacy(device, pid, lab, report):
    if not pid.isdecimal() or pid != device.shell("pidof", PACKAGE):
        return False
    verifier = load_json(lab.root / "publisher.json")["sha256"]
    patterns = variants([verifier, lab.identity["cert"], *(m.route for m in lab.mocks)])
    logs = device.adb("logcat", "-d", "--pid=" + pid, "-v", "brief", timeout=30)
    if not (logs and clean(logs, verifier, patterns) and apk_clean(patterns)
            and clean(json.dumps(report).encode(), verifier, patterns)):
        return False
    for mock in lab.mocks:
        for file in mock.directory.glob("wire-*.flv"):
            with file.open("rb") as recording:
                previous = b""
                while block := recording.read(1024 * 1024):
                    data = previous + block
                    if not clean(data, verifier, patterns):
                        return False
                    previous = data[-2048:]
    return True


def sample(s):
    counters = ("receipts", "youtubeRoute", "zapRoute", "muted", "monitorSamples", "monitorErrors",
                "monitorDrops", "monitorPartialWrites", "monitorQueueHighWater", "monitorShutdownStalled",
                "managed", "broadcasting", "held", "relaySaved", "sentVideoBytes", "videoKbps", "targetVideoKbps",
                "sendQueueHighWater", "publishOverflows", "rtspRetries", "preview", "testSession",
                "streaming", "paused", "rtspSessions", "encoderStarts", "relayStarts", "relayPauses",
                "streamProblem", "panelVisible", "exitVisible", "reviewVisible")
    return {**summary(s), **{k: s[k] for k in counters if k in s and isinstance(s[k], (bool, int))}}


def collect(control, lab, options, seconds, report, references, fault):
    control.call("testPreflight")
    before = wait(control, lambda s: not s["pairing"], 12)
    if before["pairResult"] != "ready" or not before["testSession"] or lab.gateway.sessions:
        raise RunError("Read-only test preflight failed")
    report["preflight"] = lab.gateway.preflights == 1 and not lab.gateway.accepted
    report["idle"] = lab.health()
    print("One-use enrollment and relay preflight passed", flush=True)
    control.call("start", **options, encode=True, relayTest=True, checkCodes=references is not None, limit=seconds+20)
    start = time.monotonic()
    progress = 0
    schedule = [(0, "audible"), (5, "mute"), (9, "unmute")]
    if fault:
        schedule += [(12, "before"), (13.6, "during"), (19, "after")]
    report["timeline"] = []
    try:
        while time.monotonic() - start < seconds:
            s = control.call("status")
            elapsed = time.monotonic() - start
            if references:
                for key, values in references.items():
                    digest = s.get(key + "Digest")
                    if isinstance(digest, str) and re.fullmatch("[0-9a-f]{64}", digest):
                        values.add(digest)
                if s.get("overlayCashu"):
                    report["cashu_visible"] = True
            if s.get("error") or not s["running"] or s["broadcasting"]:
                break
            if schedule and elapsed >= schedule[0][0]:
                _, action = schedule.pop(0)
                if action in ("audible", "mute", "unmute"):
                    report[action] = {"app": sample(s), "health": lab.health()}
                    control.call("mute", enabled=action == "mute")
                else:
                    report[action] = lab.health()
                    if action == "before":
                        lab.mocks[1].interrupt(2)
                print("Check", action, "at", round(elapsed, 1), "s", flush=True)
            if elapsed >= progress:
                report["timeline"].append({"s": round(elapsed, 2), "app": sample(s)})
                print("Seconds", round(elapsed, 1), "TV", s.get("swaps", 0), "receipt", s.get("receipts", 0),
                      "dual frames", [m.video_count for m in lab.mocks], flush=True)
                progress = elapsed + (1 if elapsed < 21 else 15)
            time.sleep(.25)
    finally:
        try:
            report["sending"] = sample(control.call("status"))
            report["end"] = lab.health()
        finally:
            final = stop_session(control)
        report["app"] = sample(final)
        report["elapsed"] = round(time.monotonic() - start, 2)
        report["components"] = {k: final[k].get("name") for k in ("selectedDecoder", "selectedEncoder")
                                if isinstance(final.get(k), dict)}
        deadline = time.monotonic() + 5
        while time.monotonic() < deadline:
            if lab.health()["home_detection"] == "idle":
                break
            time.sleep(.2)
        report["released"] = lab.health()
        report["pairing_unchanged"] = all(before.get(k) == final.get(k) for k in ("cameraSaved", "relaySaved", "held"))
        report["preflight_used"] = not final["testSession"]


def checks(report, fault, camera):
    s = report["app"]
    health = report["end"]
    results = report["receivers"]
    muted = report.get("unmute", {})
    previous = report.get("mute", {})
    controls = (muted and previous and muted["app"]["muted"] and not previous["app"]["muted"]
                and not report["sending"]["muted"] and s.get("monitorSamples", 0) > 1000 and not s.get("monitorErrors")
                and all(muted["health"]["outputs"][n]["received_aac"] >
                        previous["health"]["outputs"][n]["received_aac"] + 70 for n in ("youtube", "zap")))
    return {
        "private_preflight": report["preflight"] and report["preflight_used"] and report["pairing_unchanged"],
        "local_audio_independent": bool(controls),
        "single_ingress": (health["gateway_sessions"] == 1 and health["nginx"]["publishers"] == 1 and
                           not health["gateway_failures"] and s.get("connections") == 1),
        "receiver_checks": all(row["verified"] for row in results.values()),
        "detection": (report["idle"]["home_detection"] == report["released"]["home_detection"] == "idle"
                      and health["home_detection"] == "live"),
        "clean_scene": not camera or bool(s.get("htmlFrames") and s.get("overlaySynchronized")
                          and (not report.get("cashu_visible") or all(r["cashu_matches"] >= 3 for r in results.values()))),
        "receipt": (s.get("receipts", 0) >= 5 and any(t["app"].get("youtubeRoute") ==
                    t["app"].get("zapRoute") == 3 for t in report["timeline"])),
        "independent_reconnect": (not fault or ("after" in report and
            report["before"]["home_detection"] == report["after"]["home_detection"] == "live" and
            report["during"]["home_detection"] == "unknown" and results["youtube"]["segments"] == 1 and
            results["zap"]["segments"] == 2 and report["during"]["outputs"]["youtube"]["received_avc"] >
            report["before"]["outputs"]["youtube"]["received_avc"] + 25)),
        "off_air": (not s["running"] and not s.get("error") and not s["broadcasting"] and
                    s.get("swaps", 0) > 90 and report["released"]["nginx"]["publishers"] == 0),
        "secrets_absent": report["clean"],
    }


def check(profile, seconds, *, fault=True, restore=False):
    from relay_test import Lab, compare
    if profile not in ("fixture", "instar-private") or not 25 <= seconds <= 300:
        raise RunError("Choose a 25–300 second private run")
    camera = profile == "instar-private"
    if restore and not camera:
        raise RunError("Resume is available for the private camera only")
    os.umask(0o077)
    EVIDENCE.mkdir(mode=0o700, exist_ok=True)
    if shutil.disk_usage(EVIDENCE).free < 2_500_000_000:
        raise RunError("Insufficient space for two bounded private captures")
    with exclusive(), tempfile.TemporaryDirectory(dir=ROOT / ".private") as temp:
        device = Device()
        previous = device.existing_state() if restore else None
        audible = bool(previous and previous["running"] and not previous["muted"])
        installed = prepare_device(device)
        options = camera_options(device) if camera else dict(fixture=True, preview=True)
        references = {"lightning": set(), "cashu": set()} if camera else None
        out = EVIDENCE / datetime.now(timezone.utc).strftime("%Y%m%dT%H%M%SZ-dual")
        out.mkdir(mode=0o700)
        print("Evidence", out.relative_to(ROOT), flush=True)
        report = {"apk_sha256": installed, "profile": profile, "seconds": seconds, "public": False,
                  "transport": "Shield TLS via ADB to private HOME and LG1 stand-ins on Fedora", "zap_fault_s": 2 if fault else 0}
        try:
            with ExitStack() as stack:
                if not camera:
                    fixture = stack.enter_context(Fixture(LOOPBACK, LOOPBACK, Clip()))
                    stack.enter_context(device.reverse(SOURCE_PORT, fixture.port))
                control = stack.enter_context(device.control())
                if control.call("status")["running"]:
                    if not restore:
                        raise RunError("Another session owns the TV")
                    pause_saved_preview(device, control)
                health = device.health_start()
                lab = stack.enter_context(Lab(temp, seconds + 45, enroll=partial(enroll, device, control)))
                stack.enter_context(device.reverse(PORT, lab.passage.port))
                collect(control, lab, options, seconds, report, references, fault)
                report["process"] = device.health_end(health)
                if (restore and report["elapsed"] >= seconds and not report["app"].get("error")
                        and report["app"].get("cameraSaved") and not report["app"].get("relaySaved")):
                    report["restored"] = sample(saved_preview(device, control, audible=audible))
            print("Private session stopped. Checking both recordings.", flush=True)
            report["receivers"] = compare(lab, references=references, sample=out / "private-preview.jpg" if camera else None)
            report["clean"] = privacy(device, health[0], lab, report)
            report["checks"] = checks(report, fault, camera)
            report["verified"] = all(report["checks"].values())
            print("Checks", report["checks"], flush=True)
            print("Verified", report["verified"], flush=True)
            return int(not report["verified"])
        except RunError:
            raise
        except Exception as error:
            report["error"] = type(error).__name__
            raise RunError("Private test failed (" + type(error).__name__ + ")") from None
        finally:
            save(out / "dual.json", report)
