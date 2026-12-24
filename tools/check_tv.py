"""Exercise the installed launcher, D-pad, pause and exit on isolated receivers."""
import base64
from contextlib import ExitStack
from datetime import datetime, timezone
from functools import partial
import os
from pathlib import Path
import re
import tempfile
import time

from canary import stop_session
from controls import pause_saved_preview, press, saved_preview, wait
from device import Device, ACTIVITY, PACKAGE, ROOT, RunError
from fixture import Clip, Fixture
from lan_rules import SOURCE_PORT
from overlay_preview import camera_options, prepare_device
from relay.publisher import LOOPBACK
from relay.security import PORT
from relay_test import Lab, compare
from run_g1 import EVIDENCE, exclusive, save
from shield_relay import enroll, privacy, sample

MAIN = "android.intent.action.MAIN"
TV = "android.intent.category.LEANBACK_LAUNCHER"
ANDROID = "android.intent.category.LAUNCHER"


def resolve(d, category):
    result = d.shell("cmd", "package", "resolve-activity", "--brief", "-a", MAIN, "-c", category, "-p", PACKAGE)
    return result.strip().splitlines()[-1] == ACTIVITY if result.strip() else False


def launch(d):
    if not resolve(d, TV):
        raise RunError("The Android TV launcher cannot resolve the Shield app")
    # The launcher starts its resolved component explicitly. A package-only
    # implicit start would also require the unrelated DEFAULT category.
    result = d.shell("am", "start", "-W", "-a", MAIN, "-c", TV, "-f", "0x10200000", "-n", ACTIVITY, timeout=25)
    end = time.monotonic() + 5
    while time.monotonic() < end and not in_front(d):
        time.sleep(.2)
    if not in_front(d) or "Error" in result:
        raise RunError("TV app could not launch")


def in_front(d):
    # Return one boolean. Do not retrieve, record or control other apps.
    return d.shell("dumpsys window displays | grep 'mCurrentFocus=' | grep -Fq '" +
                   ACTIVITY + "' && echo yes || echo no") == "yes"


def artwork(control, out):
    info = control.call("launcher")
    if info["label"] != "Lightning Goats Stream":
        raise RunError("Unexpected launcher label")
    for name in ("icon", "banner"):
        data = base64.b64decode(info[name], validate=True)
        if not data.startswith(b"\x89PNG\r\n\x1a\n") or len(data) > 180000:
            raise RunError("Unexpected launcher image")
        (out / (name + ".png")).write_bytes(data)
    return {"label": info["label"], "icon": True, "banner": True}


def check(condition, why):
    if not condition:
        raise RunError(why)


def no_window(device, seconds=10):
    end = time.monotonic() + seconds
    while time.monotonic() < end:
        if not in_front(device):
            return True
        time.sleep(.3)
    return False


def click(device, control, name):
    status = control.call("status")
    check(status["panelVisible"] and status["focus"] == name and not status["pairing"]
          and not status["broadcasting"], "Unexpected remote focus before " + name)
    press(device, "center")


def counts(lab):
    return [v for mock in lab.mocks for v in (mock.video_count, mock.audio_count)]


def observe(control, lab, seconds, references, *, paused):
    start = time.monotonic()
    while True:
        state = control.call("status")
        check(state["running"] and state["preview"] and not state["broadcasting"] and
              state["managed"] and state["paused"] == paused and state["streaming"] != paused,
              "Unexpected private stream or preview state")
        if references:
            for key in references:
                digest = state.get(key + "Digest", "")
                if isinstance(digest, str) and re.fullmatch("[0-9a-f]{64}", digest):
                    references[key].add(digest)
        if time.monotonic() - start >= seconds:
            return dict(app=sample(state), health=lab.health(), counts=counts(lab))
        time.sleep(.4)


def exercise(device, control, lab, report, options, references):
    control.call("testPreflight")
    initial = wait(control, lambda s: not s["pairing"], 12)
    check(initial["pairResult"] == "ready" and initial["testSession"], "Private preflight failed")
    control.call("start", **options, encode=False, relayTest=True, checkCodes=references is not None, limit=150)
    control.call("mute", enabled=False)
    state = wait(control, lambda s: s.get("swaps", 0) > 90 and s.get("monitorSamples", 0) > 1000, 18)
    check(state["preview"] and not state["streaming"] and not state.get("encoderStarts")
          and not state.get("selectedEncoder") and not lab.gateway.sessions and not any(counts(lab)),
          "The camera preview started a publisher")
    report["private_preview"] = sample(state)
    print("Preview is running without an encoder. Testing confirmed start on the same camera.", flush=True)
    press(device, "center")
    press(device, "left")
    click(device, control, "stream")
    wait(control, lambda s: s["reviewVisible"], 10)
    press(device, "right")
    press(device, "center")
    wait(control, lambda s: s["streaming"] and s.get("encoderStarts") == 1, 10)
    press(device, "back")
    wait(control, lambda s: s.get("receipts", 0) >= 4 and s.get("monitorSamples", 0) > 1000, 18)
    report["before"] = observe(control, lab, 7, references, paused=False)
    check(min(counts(lab)) > 70, "No media at both receivers")
    print("Two private receivers confirmed. Testing Pause streaming.", flush=True)
    press(device, "center")
    click(device, control, "stream")
    wait(control, lambda s: s["paused"] and not s["streaming"], 5)
    until = time.monotonic() + 5
    while time.monotonic() < until and (lab.gateway.ready.is_set() or lab.instance.status()["publishers"]):
        time.sleep(.2)
    report["pause_start"] = observe(control, lab, 1, references, paused=True)
    press(device, "back")
    report["pause_end"] = observe(control, lab, 7, references, paused=True)
    a, b = report["pause_start"], report["pause_end"]
    check(a["counts"] == b["counts"] and a["health"]["home_detection"] == b["health"]["home_detection"] == "idle",
          "A receiver kept receiving during pause")
    check(b["app"]["swaps"] - a["app"]["swaps"] > 170 and b["app"]["monitorSamples"] >
          a["app"]["monitorSamples"] + 170000, "TV picture or audio stopped during pause")
    check(a["app"]["sentVideo"] == b["app"]["sentVideo"] and a["app"]["sentAudio"] == b["app"]["sentAudio"],
          "The publisher did not stay paused")
    if references is not None:
        check(b["app"]["htmlFrames"] > a["app"]["htmlFrames"] + 150, "HTML stopped during pause")
    print("Paused media counts stayed fixed while local video and sound progressed.", flush=True)
    press(device, "center")
    click(device, control, "stream")
    wait(control, lambda s: s["reviewVisible"], 10)
    press(device, "center")  # Initial focus must be Cancel.
    state = wait(control, lambda s: not s["pairing"], 6)
    check(state["paused"] and not state["streaming"] and lab.gateway.sessions == 1,
          "Cancel must leave streaming paused")
    report["cancel_safe"] = True
    click(device, control, "stream")
    wait(control, lambda s: s["reviewVisible"], 10)
    press(device, "right")
    press(device, "center")
    wait(control, lambda s: not s["paused"] and s["streaming"], 10)
    press(device, "back")
    report["resumed"] = observe(control, lab, 12, references, paused=False)
    target = state.get("videoKbps")
    check(target in (1500, 2000, 2500, 3000, 4000, 5000, 6800) and
          all(report[phase]["app"].get("targetVideoKbps") == target for phase in ("before", "resumed")),
          "The private encoder did not retain the selected bitrate")
    check(lab.gateway.sessions == 2 and min(x-y for x,y in zip(counts(lab), b["counts"])) > 150,
          "The new connections did not carry independent media")
    print("Resumed after explicit confirmation. Checking remote pause and exit.", flush=True)
    press(device, "back")
    wait(control, lambda s: s["exitVisible"], 4)
    press(device, "center")
    check(control.call("status")["streaming"], "Exit confirmation did not default to Cancel")
    report["cancel_exit_safe"] = True
    press(device, "play_pause")
    wait(control, lambda s: s["paused"] and not s["streaming"], 4)
    report["media_key"] = True
    report["final"] = sample(stop_session(control))
    check(not report["final"].get("error"), "The app stopped unexpectedly")
    check(report["final"].get("rtspSessions") == 1 and report["final"].get("encoderStarts") == 1,
          "Pause replaced the camera or encoder")
    # A paired TV has an additional Go live button on the idle panel.
    # Navigate past it without activating it and confirm focus before OK.
    for _ in range(3):
        idle = control.call("status")
        check(not any(idle[k] for k in ("running", "streaming", "broadcasting", "pairing")),
              "Expected idle TV after ending the private test")
        if idle["focus"] == "exit":
            break
        press(device, "right")
    click(device, control, "exit")
    report["exit"] = no_window(device)
    check(report["exit"], "Exit did not close the TV task")


def run(profile, *, restore):
    os.umask(0o077)
    camera = profile == "instar-private"
    if restore and not camera:
        raise RunError("Only restore the camera during a private camera test")
    EVIDENCE.mkdir(mode=0o700, exist_ok=True)
    out = EVIDENCE / datetime.now(timezone.utc).strftime("%Y%m%dT%H%M%SZ-tv")
    out.mkdir(mode=0o700)
    print("Evidence", out.relative_to(ROOT), flush=True)
    report = dict(public=False, profile=profile, verified=False)
    references = {"lightning": set(), "cashu": set()} if camera else None
    with exclusive(), tempfile.TemporaryDirectory(dir=ROOT / ".private") as temp:
        device = Device()
        try:
            audible = False
            if restore:
                state = device.existing_state()
                audible = bool(state and state["running"] and not state["muted"])
            report["apk_sha256"] = prepare_device(device)
            options = camera_options(device) if camera else dict(fixture=True, preview=True)
            report["tv_resolves"] = resolve(device, TV)
            report["android_resolves"] = resolve(device, ANDROID)
            check(report["tv_resolves"] and report["android_resolves"], "Missing launcher category")
            launch(device)
            with ExitStack() as stack:
                if not camera:
                    fixture = stack.enter_context(Fixture(LOOPBACK, LOOPBACK, Clip()))
                    stack.enter_context(device.reverse(SOURCE_PORT, fixture.port))
                ctrl = stack.enter_context(device.commands())
                if ctrl.call("status")["running"]:
                    if not restore:
                        raise RunError("Another session owns the TV")
                    pause_saved_preview(device, ctrl)
                report["artwork"] = artwork(ctrl, out)
                print("Both launcher categories resolve. Checked the installed app resources.", flush=True)
                health = device.health_start()
                lab = stack.enter_context(Lab(temp, 170, enroll=partial(enroll, device, ctrl)))
                stack.enter_context(device.reverse(PORT, lab.passage.port))
                exercise(device, ctrl, lab, report, options, references)
            launch(device)
            with device.commands() as ctrl:
                state = ctrl.call("status")
                report["reopened_idle"] = not state["running"] and not state["streaming"] and not state["broadcasting"]
                check(report["reopened_idle"], "Reopening must start off air")
                check(not state["relaySaved"] or not restore, "Unexpected pairing after private test")
                press(device, "back")
                report["back"] = no_window(device)
                check(report["back"], "Back did not return from the launcher")
            launch(device)
            with device.commands() as ctrl:
                if restore and state["cameraSaved"]:
                    report["restored"] = sample(saved_preview(device, ctrl, audible=audible))
            print("Exit and Back both closed the app. Checking independently decoded sessions.", flush=True)
            report["receivers"] = compare(lab, references=references, sample=out / "private-preview.jpg" if camera else None)
            report["health"] = device.health_end(health)
            report["clean"] = privacy(device, health[0], lab, report)
            report["verified"] = (report["clean"] and all(row["verified"] and row["segments"] == 2
                                  for row in report["receivers"].values()))
            print("Verified", report["verified"])
            return int(not report["verified"])
        except RunError as error:
            report["reason"] = str(error)
            raise
        except Exception as e:
            report["error"] = type(e).__name__
            raise RunError("TV check failed (" + type(e).__name__ + ")") from None
        finally:
            save(out / "tv.json", report)
