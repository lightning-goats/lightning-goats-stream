"""Observe, never launch or confirm a broadcast. Protect local credential fields."""
from datetime import datetime, timezone
import os
import sys
import time
from device import Device, RunError
from shield_relay import sample
from run_g1 import EVIDENCE, save


def observe():
    os.umask(0o077)
    device = Device()
    label = datetime.now(timezone.utc).strftime("%Y%m%dT%H%M%SZ-live-tv.json")
    report = {"apk_sha256": device.verified_apk(), "samples": []}
    progress, active, finished = 0, False, False
    try:
        with device.commands(attempts=2) as ctrl:
            health = device.health_start()
            start = time.monotonic()
            while time.monotonic() - start < 410:
                state = ctrl.call("status")
                if state["managed"] or state["testSession"] or not state["relaySaved"]:
                    raise RunError("The session is not a paired manual broadcast")
                elapsed = time.monotonic() - start
                if state["broadcasting"] and not active:
                    print("TV confirmed broadcast start", flush=True)
                    active = True
                    progress = 0
                if active and not state["streaming"] and not finished:
                    print("Stream ended. Checking local preview.", flush=True)
                    report["end"] = sample(state)
                    finished = True
                    progress = 0
                    end = time.monotonic()
                if elapsed >= progress:
                    s = sample(state)
                    report["samples"].append({"elapsed": round(elapsed, 2), "app": s})
                    print("Preview", s.get("swaps", 0), "sent", s.get("sentVideo", 0), s.get("sentAudio", 0),
                          "confirmed receipts", s.get("receipts", 0), "routes", s.get("youtubeRoute"), s.get("zapRoute"),
                          "paused", s.get("paused", False), flush=True)
                    progress = elapsed + 10
                if finished and time.monotonic() - end >= 5:
                    report["after"] = sample(state)
                    break
                time.sleep(.65)
            report["health"] = device.health_end(health)
    finally:
        save(EVIDENCE / label, report)
    return int(not finished)


if __name__ == "__main__":
    try:
        sys.exit(observe())
    except Exception as e:
        sys.exit("TV observation incomplete (" + type(e).__name__ + ")")
