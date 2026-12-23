"""Allow a human remote session or exercise D-pad controls against the loopback fixture."""
from datetime import datetime, timezone
import hashlib
import os
import time

from device import APK, ROOT, Device, PACKAGE, RunError
from fixture import Clip, Fixture
from run_g1 import EVIDENCE, SOURCE_PORT, exclusive, save


def press(device, direction):
    # Check active package and deliver the key in a single shell invocation.
    # Never send keys to another activity or capture the contents of its window.
    key = {"center": 23, "right": 22, "left": 21, "back": 4, "play_pause": 85}[direction]
    device.shell("dumpsys window displays | grep 'mCurrentFocus=' | grep -Fq '" + PACKAGE
                 + "/org.lightninggoats.shield.MainActivity' && input keyevent " + str(key))
    time.sleep(.35)


def wait(control, condition, seconds=8):
    until = time.monotonic() + seconds
    while time.monotonic() < until:
        status = control.call("status")
        if condition(status):
            return status
        time.sleep(.25)
    raise RunError("TV did not reach the expected state while testing remote controls")


def pause_saved_preview(device, control):
    """Only pause the camera-only TV preview for an explicit test-and-resume."""
    state = control.call("status")
    if (not state["running"] or state["managed"] or state["broadcasting"] or
            state.get("encoderEnabled") or state["relaySaved"] or state["pairing"] or
            not state["cameraSaved"] or state.get("scene") != "html" or not state["preview"]):
        raise RunError("This is not a private camera-only preview")
    if state["settingsVisible"]:
        press(device, "back")
    if state.get("panelVisible", True):
        press(device, "back")
    press(device, "center")  # Opens the camera-only panel with Stop focused.
    if control.call("status").get("focus", "stop") != "stop":
        raise RunError("Unexpected camera preview focus")
    press(device, "center")
    wait(control, lambda s: not s["running"])


def saved_preview(device, control, *, audible=False, after_pairing=False):
    """Restore a private preview explicitly requested by the operator.

    Never navigate live controls, other applications, or someone else's run.
    """
    current = control.call("status")
    if (current["running"] or not current["cameraSaved"] or current.get("managed") or
            current.get("relaySaved") and not after_pairing or current.get("pairing") or
            current.get("testSession") or current.get("broadcasting") or current.get("streaming")):
        raise RunError("The TV must be idle with the expected saved camera")
    for _ in range(3):
        press(device, "left")
    if control.call("status").get("focus", "preview") != "preview":
        raise RunError("The private preview button was not selected")
    press(device, "center")
    state = wait(control, lambda s: s["running"] and s.get("scene") == "html" and
                 s.get("htmlFrames", 0) > 12, seconds=15)
    if state.get("managed") or state.get("encoderEnabled") or state.get("broadcasting") or not state["preview"]:
        raise RunError("Unexpected preview state")
    if audible and state["muted"]:
        press(device, "center")
        press(device, "right")
        press(device, "right")
        press(device, "center")
        state = wait(control, lambda s: s["running"] and not s["muted"] and s.get("monitorSamples", 0) > 100)
        press(device, "back")
    return state


def exercise(device, control, fixture):
    if control.call("status")["running"]:
        raise RunError("Unexpected active program")
    press(device, "center")
    initial = wait(control, lambda s: s["running"] and s.get("swaps", 0) >= 45)
    press(device, "center")  # Show the panel, focused on Stop.
    press(device, "right")   # Detach preview.
    press(device, "center")
    detached = wait(control, lambda s: not s["preview"] and s["running"])
    press(device, "center")
    attached = wait(control, lambda s: s["preview"] and s.get("attachments", 0) >= 2
                    and s.get("swaps", 0) >= detached["swaps"] + 30)
    press(device, "left")
    press(device, "center")
    final = wait(control, lambda s: not s["running"])
    if (any(s.get("connections", 0) or s.get("selectedEncoder") for s in (initial, detached, attached, final))
            or fixture.sessions != 1 or fixture.errors or final.get("error")):
        raise RunError("Manual preview did not remain private, stable and single-session")
    return {"start": True, "detach": True, "reattach": True, "stop": True,
            "swaps": final["swaps"], "attachments": final["attachments"], "sessions": fixture.sessions,
            "publish_connections": 0, "encoder": False, "local_muted": initial["muted"]}


def remote(*, automatic):
    os.umask(0o077)
    (ROOT / ".private").mkdir(mode=0o700, exist_ok=True)
    EVIDENCE.mkdir(mode=0o700, exist_ok=True)
    with exclusive():
        device = Device()
        device.install()
        with Fixture("127.0.0.1", "127.0.0.1", Clip()) as fixture, device.reverse(SOURCE_PORT, fixture.port), \
                device.control() as control:
            # Never open a saved camera when exercising the synthetic D-pad workflow.
            control.call("testControls")
            if automatic:
                result = exercise(device, control, fixture)
                result["apk_sha256"] = hashlib.sha256(APK.read_bytes()).hexdigest()
                result["utc"] = datetime.now(timezone.utc).isoformat()
                save(EVIDENCE / "remote-controls.json", result)
                return result
            print("Select Test preview on the Shield in the next two minutes. Center opens controls. "
                  "Select Stop to finish. This is a synthetic preview with publishing disarmed.", flush=True)
            wait(control, lambda s: s["running"], seconds=120)
            final = wait(control, lambda s: not s["running"], seconds=615)
            if final.get("error") or final.get("connections"):
                raise RunError("Manual private preview failed")
            return {"preview_swaps": final.get("swaps", 0), "rtsp_sessions": fixture.sessions}
