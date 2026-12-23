"""Offscreen browser motion diagnostic using a synthetic 200 CSS pixel/s ticker."""
from contextlib import ExitStack, contextmanager
from datetime import datetime, timezone
from http.server import BaseHTTPRequestHandler, HTTPServer
import json
import os
from pathlib import Path
import tempfile
import threading
import time

import av
import numpy as np

from canary import stop_session
from device import Device, ROOT, RunError
from fixture import Clip, Fixture
from overlay_preview import summary
from receiver import Receiver
from run_g1 import EVIDENCE, SINK_PORT, SOURCE_PORT, exclusive, save
from wire import yuv

WEB_PORT = 18795
LOOPBACK = "127.0.0.1"
# The empty elements exercise the scene readiness contract without payment data.
HTML = b"""<!doctype html><html><head><meta name="viewport" content="width=1920,initial-scale=1">
<style>body{margin:0}#bar{position:absolute;top:1040px;width:1920px;height:40px;background:black;
overflow:hidden}#ticker{position:absolute;top:10px;color:white;white-space:nowrap;font:bold 14px/16px sans-serif;
will-change:transform}</style></head><body><div id="container"><div id="connection" data-state="live" hidden></div>
<div id="qr-image" hidden><svg></svg></div><div id="bar"><span id="ticker"></span></div></div>
<script src="/overlay.js"></script></body></html>"""
SCRIPT = b"""const text = document.getElementById("ticker");
text.textContent = "Scrolling text  |  camera motion  |  abcdefghijklmnopqrstuvwxyz  |  1234567890  ".repeat(140);
let start;
function frame(ms) {
  if (start === undefined) start=ms;
  text.style.transform='translateX('+(-(ms-start)*0.2)+'px)';
  requestAnimationFrame(frame);
}
requestAnimationFrame(frame);"""


class Page(BaseHTTPRequestHandler):
    def log_message(self, *args):
        pass

    def do_GET(self):
        reply = {"/overlay.html": ("text/html", HTML), "/overlay.js": ("application/javascript", SCRIPT)}
        if self.path not in reply:
            self.send_error(404)
            return
        mime, content = reply[self.path]
        self.send_response(200)
        self.send_header("Content-Type", mime)
        self.send_header("Content-Length", str(len(content)))
        self.end_headers()
        self.wfile.write(content)


@contextmanager
def page_server():
    with HTTPServer((LOOPBACK, 0), Page) as server:
        worker = threading.Thread(target=server.serve_forever, daemon=True)
        worker.start()
        try:
            yield server.server_port
        finally:
            server.shutdown()
            worker.join(timeout=2)


def displacement(before, after):
    """Find the horizontal shift between two decoded text strips, ignoring both ends."""
    windows = np.lib.stride_tricks.sliding_window_view(before, len(before) - 32)
    return int(np.argmin(np.mean(np.abs(windows - after[16:-16]), axis=1))) - 16


def measure(path):
    shifts = []
    prev = None
    intervals = []
    gaps = 0
    with av.open(str(path)) as capture:
        for frame in capture.decode(video=0):
            y, _, _ = yuv(frame)
            strip = y[1048:1070, 260:1660].mean(axis=0)
            if frame.time < 4 or np.std(strip) < 12 or y[1042:1046, 200:1700].mean() > 33:
                prev = None
                continue
            if prev is not None:
                delta = frame.time - previous_time
                if 0.025 < delta < .042:
                    shifts.append(displacement(prev, strip))
                    intervals.append(delta)
                else:
                    gaps += 1
            prev, previous_time = strip, frame.time
    if len(shifts) < 100:
        raise RunError("Not enough decoded ticker frames")
    steps = np.asarray(shifts)
    return {"adjacent_frames": len(shifts), "static_pairs": int((steps == 0).sum()),
            "program_gaps": gaps, "program_fps": round(len(shifts) / sum(intervals), 3),
            "one_update_per_frame": bool(np.all(steps > 0) and not gaps),
            "motion_fps": round(float((steps > 0).sum()) / sum(intervals), 3),
            "median_shift_px": float(np.median(steps)), "p95_shift_px": float(np.percentile(steps, 95)),
            "mean_px_per_s": round(float(steps.sum()) / sum(intervals), 2),
            "histogram": {str(int(s)): int(n) for s, n in zip(*np.unique(steps, return_counts=True))}}


def check():
    os.umask(0o077)
    EVIDENCE.mkdir(exist_ok=True, mode=0o700)
    with exclusive(), tempfile.TemporaryDirectory(dir=ROOT / ".private") as work:
        device = Device()
        apk = device.verified_apk()
        with ExitStack() as stack:
            fixture = stack.enter_context(Fixture(LOOPBACK, LOOPBACK, Clip()))
            sink = stack.enter_context(Receiver(LOOPBACK, LOOPBACK, work))
            web = stack.enter_context(page_server())
            for local, assigned in ((SINK_PORT, sink.port), (SOURCE_PORT, fixture.port), (WEB_PORT, web)):
                stack.enter_context(device.reverse(local, assigned))
            control = stack.enter_context(device.control())
            if control.call("status")["running"]:
                raise RunError("Another session owns the TV")
            control.call("start", fixture=True, preview=False, encode=True, limit=28, sink=LOOPBACK,
                         sinkPort=SINK_PORT, route=sink.route, overlay=f"http://{LOOPBACK}:{WEB_PORT}/overlay.html")
            try:
                start = time.monotonic()
                while time.monotonic() - start < 15:
                    if not control.call("status")["running"]:
                        break
                    time.sleep(.4)
            finally:
                result = summary(stop_session(control))
        if sink.errors or sink.sessions != 1 or fixture.errors or result.get("error"):
            raise RunError("Synthetic motion check failed before decode")
        data = {"apk_sha256": apk, "test": "Offscreen HTML 200px/s", "app": result,
                "decoded": measure(Path(work) / "wire-0.flv")}
        report = EVIDENCE / datetime.now(timezone.utc).strftime("%Y%m%dT%H%M%SZ-scroll.json")
        save(report, data)
        print(report.name)
        print(json.dumps(data, indent=2))
        return int(not data["decoded"]["one_update_per_frame"])
