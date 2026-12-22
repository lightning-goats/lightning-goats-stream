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
    key = {"center": 23, "right": 22, "left": 21, "back": 4}[direction]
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
