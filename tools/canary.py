"""Disposable RTSP authentication and leak checks. Only boolean outcomes leave the scanner."""
import base64
import contextlib
import json
import secrets
import subprocess
import tempfile
import time
import urllib.parse
import zipfile
from pathlib import Path

from device import APK, PACKAGE, RunError, ROOT
from fixture import Clip, Fixture
from lan_rules import SINK_PORT, SOURCE_PORT
from paired_lan import invitation
from receiver import Receiver


def variants(values):
    patterns = set()
    for value in values:
        raw = value.encode()
        patterns.add(raw)
        patterns.add(value.encode("utf-16le"))
        patterns.add(urllib.parse.quote(value, safe="").encode())
        patterns.add(urllib.parse.quote_plus(value).encode())
        patterns.add(base64.b64encode(raw).rstrip(b"="))
        patterns.add(base64.urlsafe_b64encode(raw).rstrip(b"="))
        patterns.add(raw.hex().encode())
    return patterns


def contains(data, patterns):
    return any(pattern in data for pattern in patterns)


def apk_clean(patterns):
    with zipfile.ZipFile(APK) as apk:
        return all(not contains(apk.read(name), patterns) for name in apk.namelist())


def inspect_logs(device, pid, patterns):
    if not pid.isdecimal():
        raise RunError("Lost G1 process before canary check")
    data = device.adb("logcat", "-d", "--pid=" + pid, "-v", "brief", timeout=30)
    if not data:
        raise RunError("G1 process logging unavailable")
    return not contains(data, patterns)


def stop_session(control):
    control.call("stop")
    for _ in range(40):
        state = control.call("status")
        if not state["running"]:
            return state
        time.sleep(.25)
    raise RunError("The previous session is still stopping")


def verify_canary_media(directory):
    from wire import decoded
    try:
        analysis = decoded(Path(directory) / "wire-0.flv", fixture=True)
    except Exception:
        raise RunError("Canary could not independently decode the received media") from None
    if (analysis["markers"] or analysis["corrupt"] or analysis["frames"] < 100
            or analysis["audio"] < 120 or not analysis["states"]
            or analysis["states"][0]["qr"] != "SHIELD-G1-A"):
        raise RunError("Authenticated media failed the independent decoder checks")


def exercise(device, clip=None, *, lan=None, fedora_connect=False):
    clip = clip or Clip()
    user = "test-" + secrets.token_hex(9)
    password = "G1!@:/?+" + secrets.token_hex(12)
    token = user + ":" + password
    auth = "Basic " + base64.b64encode(token.encode()).decode()
    checked = []
    patterns = variants((user, password, password[8:], token))
    if not contains(auth.encode(), patterns):
        raise RunError("Canary detector did not recognize the encoded positive control")
    if not apk_clean(patterns):
        raise RunError("Unexpected test credential in debug APK")
    with tempfile.TemporaryDirectory(dir=ROOT / ".private") as temp, device.control() as control:
        pid = device.shell("pidof", PACKAGE)
        for denied in (True, False):
            with contextlib.ExitStack() as stack:
                addr, peer = lan or ("127.0.0.1", "127.0.0.1")
                invite = invitation(addr, peer) if fedora_connect else None
                if invite:
                    patterns.update(variants([invite["lanSecret"]]))
                fixture = stack.enter_context(Fixture(addr, peer, clip, SOURCE_PORT if lan else 0,
                                                      auth=auth, invite=invite))
                sink = stack.enter_context(Receiver(addr, peer, temp, SINK_PORT if lan else 0, invite=invite))
                if not lan:
                    stack.enter_context(device.reverse(SOURCE_PORT, fixture.port))
                    stack.enter_context(device.reverse(SINK_PORT, sink.port))
                reply = control.call("start", source=addr, sink=addr, sourcePort=SOURCE_PORT,
                                     sinkPort=SINK_PORT, route=sink.route,
                                     fixture=True, preview=True, encode=True, limit=18, user=user,
                                     password=password + ("!" if denied else ""), **(invite or {}))
                checked.append(reply)
                deadline = time.monotonic() + 12
                try:
                    while time.monotonic() < deadline:
                        state = control.call("status")
                        checked.append(state)
                        if not state["running"] or sink.video_count >= 110:
                            break
                        fixture.signal(state)
                        sink.signal(state)
                        time.sleep(.3)
                finally:
                    result = stop_session(control)
                    checked.append(result)
                if denied:
                    if not result.get("rtspCode") and result.get("rtspError") in (
                            "ConnectException", "SocketTimeoutException", "NoRouteToHostException"):
                        raise RunError("The paired Shield could not reach the isolated RTSP fixture")
                    if "AccessDenied" not in result.get("error", "") or sink.video_count or fixture.sessions:
                        raise RunError("Negative RTSP authentication control failed")
                elif (sink.video_count < 100 or sink.audio_count < 120 or result.get("adtsUnits", 0) < 120 or
                      len(sink.captures) != 1 or
                      not all(sink.captures[0].values()) or result.get("error") or fixture.errors or sink.errors):
                    raise RunError("Authenticated fixture failed during canary")
        verify_canary_media(temp)
        clean_log = inspect_logs(device, pid, patterns)
        clean_media = all(not contains(p.read_bytes(), patterns) for p in Path(temp).iterdir())
        clean_report = not contains(json.dumps(checked).encode(), patterns)
        if not (clean_log and clean_media and clean_report):
            raise RunError("Fake credentials appeared outside the RTSP request. Camera tests blocked")
    return {"positive_detector": True, "invalid_auth_rejected": True, "valid_auth_decoded": True,
            "nested_adts_decoded": True,
            "app_log_clean": True, "apk_clean": True, "diagnostics_clean": True,
            "capture_clean": True, "profile_transferred": False}
