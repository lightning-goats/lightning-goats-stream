"""Supervised display sleep on a synthetic source and two local TLS receivers."""
from contextlib import ExitStack
from functools import partial
import argparse
import select
import sys
import time
import tempfile

from canary import stop_session
from check_scroll import WEB_PORT, page_server, measure
from check_tv import check, click, counts, launch
from controls import press, wait
from device import Device, ROOT
from fixture import Clip, Fixture
from lan_rules import SOURCE_PORT
from relay.publisher import LOOPBACK
from relay.security import PORT
from relay_test import Lab, compare
from run_g1 import exclusive
from shield_relay import enroll


def run(physical=False):
    device = Device()
    with exclusive(), tempfile.TemporaryDirectory(dir=ROOT / ".private") as temp:
        print("Installed", device.verified_apk(), flush=True)
        check(not (device.existing_state() or {}).get("running"), "Already running")
        launch(device)
        with ExitStack() as stack:
            fixture = stack.enter_context(Fixture(LOOPBACK, LOOPBACK, Clip()))
            stack.enter_context(device.reverse(SOURCE_PORT, fixture.port))
            stack.enter_context(device.reverse(WEB_PORT, stack.enter_context(page_server())))
            control = stack.enter_context(device.commands())
            lab = stack.enter_context(Lab(temp, 300, enroll=partial(enroll, device, control)))
            stack.enter_context(device.reverse(PORT, lab.passage.port))
            control.call("testPreflight")
            wait(control, lambda s: s["testSession"] and not s["pairing"], 15)
            control.call("start", fixture=True, preview=True, encode=False, relayTest=True, limit=270,
                         overlay=f"http://{LOOPBACK}:{WEB_PORT}/overlay.html")
            wait(control, lambda s: s.get("htmlFrames", 0) > 60 and s.get("swaps", 0) > 60, 18)
            press(device, "center")
            press(device, "left")
            click(device, control, "stream")
            wait(control, lambda s: s["reviewVisible"] and s["managed"], 10)
            press(device, "right")
            press(device, "center")
            wait(control, lambda s: s["streaming"] and s["transferActive"] and min(counts(lab)) > 100, 18)
            print("Two private receivers active.", flush=True)
            if physical:
                print("Turn off the TV with its own remote. Press Enter here after turning it back on.", flush=True)
            try:
                if not physical:
                    device.shell("input keyevent KEYCODE_SLEEP")
                initial = counts(lab)
                for i in range(60 if physical else 5):
                    if physical:
                        if select.select([sys.stdin], [], [], 3)[0]:
                            check(sys.stdin.readline() != "", "No operator confirmation")
                            break
                    else:
                        time.sleep(3)
                    state = control.call("status")
                    # Do not let adb shell consume the operator's Enter key.
                    power = device.shell("-n", "dumpsys power | grep mWakefulness=")
                    current = counts(lab)
                    print(power, current, {k: state.get(k) for k in
                          ("foreground", "transferActive", "streaming", "htmlFrames", "swaps")}, flush=True)
                    check(state["streaming"] and state["transferActive"] and not state["broadcasting"]
                          and all(a > b for a, b in zip(current, initial)), "Sender or receiver stalled")
                    initial = current
                    if not physical:
                        check("Asleep" in power and not state["foreground"], "Shield did not sleep")
                else:
                    check(not physical, "Timed out waiting for TV")
            finally:
                if not physical:
                    device.shell("input keyevent KEYCODE_WAKEUP")
            state = wait(control, lambda s: s["foreground"] and s["preview"] and s["streaming"], 12)
            wait(control, lambda s: s["swaps"] > state["swaps"] + 30)
            press(device, "play_pause")
            wait(control, lambda s: s["paused"] and not s["transferActive"])
            stop_session(control)
            check(not control.call("status")["running"], "Test did not stop")
        for mock in lab.mocks:
            motion = measure(mock.directory / "wire-0.flv")
            print("Motion", motion, flush=True)
            check(motion["motion_fps"] >= 27 and 175 <= motion["mean_px_per_s"] <= 225
                  and motion["adjacent_frames"] > 0.85 * mock.video_count - 120,
                  "Decoded ticker froze, disappeared or ran at the wrong speed")
        for name, result in compare(lab).items():
            print(name, result["verified"], result["decoded_video"], result["decoded_audio"])
            check(result["verified"] and result["segments"] == 1, "Receiver check failed")


if __name__ == "__main__":
    parser = argparse.ArgumentParser()
    parser.add_argument("--physical", action="store_true", help="Use the actual TV remote with an operator")
    run(parser.parse_args().physical)
