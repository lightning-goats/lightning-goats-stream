"""Staffed commissioning workflow. No ADB click authorizes pairing or publishing."""
from contextlib import contextmanager
from datetime import datetime, timezone
import hashlib
import json
import os
from pathlib import Path
import re
import select
import sys
import time

from controls import pause_saved_preview, saved_preview, wait
from device import Device, RunError
from run_g1 import exclusive
from shield_relay import relay_identity, wait_for_validity
from station import hosts, receive, session, probe, write_evidence


@contextmanager
def allowance(role):
    expected = 1 if role == "home" else 2
    with session(role, "temporary-test-access", {"seconds": 1200}) as proc:
        start = receive(proc)
        if not start.get("ready") or start.get("rules") != expected:
            raise RunError("Unable to verify the temporary rule count")
        print(role.upper(), "temporary rules checked", expected, flush=True)
        try:
            yield proc
        finally:
            proc.stdin.close()
            result = receive(proc, 25)
            if result != {"removed": expected, "verified": True}:
                raise RunError("Could not verify test rule removal on " + role.upper())
            name = datetime.now(timezone.utc).strftime("%Y%m%dT%H%M%SZ-access-") + role
            write_evidence(name, {"role": role, "applied": expected, "expires": int(start["expires"]), **result})
            print(role.upper(), "temporary rules removed and verified", expected, flush=True)


def window():
    if not sys.stdin.isatty():
        raise RunError("Keep this terminal open while testing")
    with allowance("lg1") as edge:
        probe()
        with allowance("home") as home, session("home", "passage", {"minutes": 15}) as passage:
            if receive(passage) != {"ready": True}:
                raise RunError("Private HOME passage unavailable")
            print("Ready for pairing or a supervised broadcast. Enter closes the private path.", flush=True)
            select.select([sys.stdin, edge.stdout, home.stdout, passage.stdout], [], [], 890)
            passage.stdin.close()
            done = receive(passage)
            if not done.get("closed"):
                raise RunError("Passage shutdown unknown")
            print("HOME passage closed", int(done["accepted"]), "accepted", int(done["errors"]), "errors", flush=True)


def enroll():
    from camera import require_canary
    identity, fingerprint = relay_identity(hosts()["lan"])
    with exclusive():
        device = Device()
        if device.verified_apk() != require_canary()["apk_sha256"]:
            raise RunError("Installed app differs from private verification")
        wait_for_validity(device, identity)
        with device.control() as ctrl:
            previous = ctrl.call("status")
            if (previous.get("held") or previous.get("relaySaved") or previous.get("managed")
                    or previous.get("pairing") or not previous.get("cameraSaved")):
                raise RunError("Check camera, pending work, hold or prior pairing")
            if previous["running"]:
                pause_saved_preview(device, ctrl)
            try:
                with session("lg1", "enroll") as proc:
                    token = receive(proc)["invitation"]
                    if not re.fullmatch(r"[0-9]{6}", token):
                        raise RunError("LG1 did not return a valid invitation")
                    ctrl.call("pairRelay", identity=identity, code=token)
                    del token
                    print("Confirm on the TV only if the public certificate fingerprint matches", fingerprint, flush=True)
                    result = wait(ctrl, lambda s: not s["pairing"], 117)
                    if result.get("pairResult") != "paired" or not result["relaySaved"]:
                        raise RunError("Pairing was declined, timed out, or did not reach LG1")
                    if receive(proc) != {"paired": True}:
                        raise RunError("Pairing incomplete. Revoke that invitation.")
                    print("Pairing confirmed by both Shield and LG1. Off air.", flush=True)
            finally:
                status = ctrl.call("status")
                if previous["running"] and not status["running"] and not status["pairing"]:
                    view = saved_preview(device, ctrl, after_pairing=True, audible=not previous["muted"])
                    print("Preview restored", bool(view["preview"]), "publishing", bool(view["streaming"]), flush=True)


def trial(plaintext):
    if not sys.stdin.isatty():
        raise RunError("Supervised tests require a terminal")
    payload = {"duration": 119, "plaintext_zap": plaintext}
    label = datetime.now(timezone.utc).strftime("%Y%m%dT%H%M%SZ-provider")
    history = []
    with session("lg1", "trial", payload) as proc:
        start = receive(proc)
        if start != {"awaiting_home": True}:
            raise RunError("LG1 did not enter private setup")
        print("LG1 is waiting for HOME’s authenticated test route. Off air.", flush=True)
        until = time.monotonic() + 720
        try:
            while time.monotonic() < until:
                ready = select.select([sys.stdin, proc.stdout], [], [], 10)[0]
                if sys.stdin in ready and not proc.stdin.closed:
                    sys.stdin.readline()
                    proc.stdin.close()
                    print("Stop requested", flush=True)
                if proc.stdout not in ready:
                    continue
                event = receive(proc)
                # The relay sends fixed health fields only. Check those fields
                # locally before displaying or keeping any test evidence.
                if not valid_health(event):
                    raise RunError("Unexpected provider diagnostic")
                history.append(event)
                if event.get("armed"):
                    print("LG1 ready. Waiting for HOME detection and physical TV confirmation.", flush=True)
                elif "running" in event:
                    print("Media", event["video"], event["audio"], "accepted",
                          [n for n, h in event["received"].items() if h["publish_hint"]],
                          "elapsed", event["elapsed"], flush=True)
                elif event.get("media_closed"):
                    print("Media stopped. Read-only offline checks remain available.", event, flush=True)
                elif event.get("finished"):
                    print("Trial relay closed.", flush=True)
                    return
        finally:
            write_evidence(label, {"timeline": history})


def valid_health(event):
    if type(event) is not dict:
        return False
    numbers = {"video", "audio", "sessions", "max_seconds", "preflights", "elapsed", "active_seconds",
               "failures", "armed", "media_closed", "plaintext_zap", "running", "finished", "tls",
               "connected", "publish_hint", "connections", "accepted", "sent_bytes", "received_bytes", "recent_send"}
    for key, val in event.items():
        if key in numbers and type(val) in (float, bool, int):
            continue
        if key in ("received", "provider_attempts", "provider_acceptances") and type(val) is dict and set(val) == {"youtube", "zap"}:
            if all(valid_health(x) if key == "received" else type(x) is int for x in val.values()):
                continue
        return False
    return True
