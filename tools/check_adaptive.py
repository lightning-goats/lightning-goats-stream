"""Exercise real Shield rate control against isolated, throttled loopback receivers."""
import argparse
import asyncio
from contextlib import ExitStack
from functools import partial
import os
import tempfile
import threading
import time

from canary import stop_session
from controls import wait
from device import Device, ROOT, RunError
from fixture import Clip, Fixture
from lan_rules import SOURCE_PORT
from relay.publisher import LOOPBACK
from relay.security import PORT
from relay_test import Lab, compare
from run_g1 import EVIDENCE, exclusive, save
from shield_relay import enroll


def check(deep=False, provider=False):
    os.umask(0o077)
    destination = EVIDENCE / ("adaptive-provider.json" if provider else "adaptive-deep.json" if deep else "adaptive.json")
    report = {"public": False, "samples": [], "deep": deep, "provider": provider}
    with exclusive(), tempfile.TemporaryDirectory(dir=ROOT / ".private") as folder:
        d = Device()
        report["apk"] = d.verified_apk()
        state = d.existing_state() or {}
        if state.get("running") or state.get("rateMode") != "AUTO" or state.get("pairing"):
            raise RunError("Select Auto 2.5–4 in standby first")
        with ExitStack() as stack:
            fixture = stack.enter_context(Fixture(LOOPBACK, LOOPBACK, Clip()))
            stack.enter_context(d.reverse(SOURCE_PORT, fixture.port))
            c = stack.enter_context(d.control())
            lab = stack.enter_context(Lab(folder, 210, enroll=partial(enroll, d, c)))
            stack.enter_context(d.reverse(PORT, lab.passage.port))
            c.call("testPreflight")
            status = wait(c, lambda s: not s["pairing"], 12)
            if status["pairResult"] != "ready" or not status["testSession"]:
                raise RunError("No private grant")
            slow = threading.Event()
            normal = lab.passage.pipe

            async def limited(reader, writer, timeout):
                if timeout != 10:
                    return await normal(reader, writer, timeout)
                while block := await asyncio.wait_for(reader.read(16384), timeout):
                    if slow.is_set():
                        await asyncio.sleep(len(block) / 245000)
                    writer.write(block)
                    await asyncio.wait_for(writer.drain(), 5)

            if provider:
                # Only the mock zap feedback is congested. The actual passage
                # stays unthrottled, so a local bottleneck cannot drive this test.
                bridge = next(b for b in lab.bridges if b.target.name == "zap")
                health = bridge.health

                def congested():
                    return dict(health(), queue_level=3 if slow.is_set() else 1)

                bridge.health = congested
            else:
                lab.passage.pipe = limited
            c.call("start", fixture=True, preview=True, encode=True, relayTest=True, limit=165)
            start = time.monotonic()
            reduced = recovered = None
            last = -1
            try:
                while time.monotonic() - start < 150:
                    s = c.call("status")
                    now = time.monotonic() - start
                    if s.get("error") or not s["running"] or s["broadcasting"] or s.get("rateRejected"):
                        raise RunError("Adaptive fixture stopped or hardware rejected bitrate")
                    target = s.get("targetVideoKbps", 4000)
                    if target <= (2500 if deep else 3500) and reduced is None and slow.is_set():
                        reduced = now
                        slow.clear()
                    if reduced is None and 12 <= now < 26:
                        slow.set()
                    if now >= 26:
                        slow.clear()
                    if reduced is not None and target == 4000:
                        recovered = recovered or now
                    if int(now) != last:
                        last = int(now)
                        rec = {k: s.get(k, 0) for k in ("sentVideoBytes", "sentVideo", "oldestMs", "ackOverdueMs", "sendQueue",
                               "rateChanges", "publishRetries", "publishOverflows", "connections", "encoderStarts")}
                        rec.update(seconds=round(now, 2), target=target)
                        report["samples"].append(rec)
                        if last % 10 == 0 or target != report.get("previous"):
                            print(last, target, rec["oldestMs"], rec["sentVideo"], flush=True)
                        report["previous"] = target
                    if (recovered and now - recovered >= 10) or (reduced is None and now > 34):
                        break
                    time.sleep(.22)
            finally:
                slow.clear()
                stop_session(c)
                save(destination, report)
        report["receivers"] = compare(lab)
        samples = report["samples"]
        # Exclude transients. Use media frames, not wall time while draining a backlog.
        rates = {}
        for a, b in zip(samples, samples[5:]):
            if a["target"] == b["target"] and a["sentVideo"] and b["sentVideo"] > a["sentVideo"]:
                kbps = (b["sentVideoBytes"] - a["sentVideoBytes"]) * .24 / (b["sentVideo"] - a["sentVideo"])
                rates.setdefault(str(b["target"]), []).append(round(kbps))
        from statistics import median
        report["measured_kbps"] = {k: median(v) for k, v in rates.items()}
        end = samples[-1]
        report["verified"] = bool(reduced and recovered and end["connections"] == 1
            and end["encoderStarts"] in (1, 1 + end["rateChanges"])
            and not end["publishOverflows"] and not end["publishRetries"] and
            all(m["verified"] for m in report["receivers"].values()) and
            any(v < report["measured_kbps"].get("4000", 0) * .94 for k, v in report["measured_kbps"].items() if k != "4000"))
        save(destination, report)
        print("measured", report["measured_kbps"], "verified", report["verified"])
        return int(not report["verified"])


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    mode = parser.add_mutually_exclusive_group()
    mode.add_argument("--deep", action="store_true", help="Hold the bottleneck until the 2.5 Mbps floor")
    mode.add_argument("--provider", action="store_true", help="Simulate only mock zap queue pressure")
    args = parser.parse_args()
    raise SystemExit(check(args.deep, args.provider))
