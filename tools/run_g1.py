"""Own the G1 device, route and evidence lifetime. Never configure a system service."""
from contextlib import ExitStack, contextmanager, suppress
from datetime import datetime, timezone
import fcntl
import hashlib
import json
import os
import re
import shlex
import shutil
import socket
import subprocess
import time
from types import SimpleNamespace

from camera import inspect_tracks, require_canary
from canary import exercise, stop_session
from device import APK, Device, PACKAGE, ROOT, RunError
from fixture import Clip, Fixture
from lan_rules import SINK_PORT, SOURCE_PORT, temporary
from profile_g1 import CONFIG, load
from receiver import Receiver

EVIDENCE = ROOT / "evidence"
WARMUP = 10
# E is confined to the synthetic profile. Muting and simulated network loss never touch production.
FAULT_PLAN = [
    (5 + i * 4 + offset, "preview", {"enabled": enabled})
    for i in range(10) for offset, enabled in ((0, False), (2, True))
] + [
    (46, "settings", {"enabled": True}), (50, "mute", {"enabled": False}),
    (53, "mute", {"enabled": True}), (56, "settings", {"enabled": False}),
    (57, "dismiss", {}), (60, "slow", {"ms": 180}), (70, "slow", {"ms": 0}),
    (80, "interrupt_rtsp", {}), (120, "interrupt_receiver", {})
]


def save(path, value):
    tmp = path.with_suffix(path.suffix + ".tmp")
    tmp.write_text(json.dumps(value, indent=2, allow_nan=False) + "\n")
    tmp.replace(path)


def build():
    sdk = os.environ.get("ANDROID_HOME") or os.environ.get("ANDROID_SDK_ROOT")
    if sdk or (ROOT / ".private/sdk/platforms/android-35/android.jar").is_file() or (ROOT / "local.properties").exists():
        command = ["./gradlew", "assembleDebug", "test", "lint", "--console", "plain"]
        method = "Gradle Android plugin"
    else:
        command = ["python3", "tools/open/build.py"]
        method = "AOSP Maven tools / API 30 framework"
    if subprocess.run(command, cwd=ROOT).returncode or not APK.is_file():
        raise RunError("Debug build failed")
    digest = hashlib.sha256(APK.read_bytes()).hexdigest()
    APK.with_suffix(".apk.sha256").write_text(f"{digest}  {APK.name}\n")
    return {"apk_sha256": digest, "build": method}


def challenge(device, clip, transport="reverse", temporary_firewall=False, *, show_fixture=True):
    audit = []
    lan = route(device, transport) if transport == "lan" else None
    with ExitStack() as stack:
        if temporary_firewall and lan:
            stack.enter_context(temporary(*lan, (SOURCE_PORT, SINK_PORT), 60, audit))
        result = exercise(device, clip, lan=lan, show_fixture=show_fixture)
    result["transport"] = transport
    result["runtime_rules"] = audit
    result["apk_sha256"] = device.verified_apk()
    result["tested_at"] = datetime.now(timezone.utc).isoformat()
    save(ROOT / ".private/canary.json", result)
    return result


def route(device, transport):
    if transport == "reverse":
        return "127.0.0.1", "127.0.0.1"
    peer = device.lan_ip()
    with socket.socket(socket.AF_INET, socket.SOCK_DGRAM) as link:
        link.connect((peer, SOURCE_PORT))
        return link.getsockname()[0], peer


def memory(device):
    # Collect from the system without asking the measured process to dump
    # its heap and perturb its GC cadence during the run.
    data = device.shell("dumpsys", "meminfo", "--local", PACKAGE, timeout=6)
    result = {}
    for key, label in (("pssKb", "TOTAL PSS"), ("rssKb", "TOTAL RSS"), ("graphicsKb", "Graphics"),
                       ("javaKb", "Java Heap"), ("nativeKb", "Native Heap"), ("codeKb", "Code"),
                       ("stackKb", "Stack"), ("otherKb", "Private Other"), ("systemKb", "System")):
        match = re.search(label + r":\s*(\d+)", data)
        if match:
            result[key] = int(match[1])
    return result


def surface_samples(device, layer, seen, output):
    values = device.shell("dumpsys SurfaceFlinger --latency " + shlex.quote(layer), timeout=4)
    count = 0
    for row in values.splitlines():
        columns = row.split()
        if len(columns) != 3 or not all(item.isdigit() for item in columns):
            continue
        desired, actual, ready = map(int, columns)
        if min(desired, actual, ready) <= 0 or max(desired, actual, ready) >= (1 << 62) or desired in seen:
            continue
        output.write(f"{desired},{actual},{ready}\n")
        seen.add(desired)
        count += 1
    output.flush()
    return count


def find_layer(device):
    layers = device.shell("dumpsys SurfaceFlinger --list | grep -F " + PACKAGE + " || true")
    for layer in layers.splitlines():
        if layer.startswith("SurfaceView") and PACKAGE in layer:
            return layer
    return None


def session_options(directory, options, device, stack, clip, description):
    host, peer = route(device, description["transport"])
    reverse = description["transport"] == "reverse"
    sink = fixture = None
    if description.get("temporary_firewall"):
        if reverse:
            raise RunError("Temporary rules require direct LAN mode")
        ports = [p for p, enable in ((SOURCE_PORT, options["fixture"]), (SINK_PORT, options["encode"])) if enable]
        stack.enter_context(temporary(host, peer, ports, description["seconds"] + description["warmup"],
                                      description.setdefault("runtime_rules", [])))
    if options["encode"]:
        sink = stack.enter_context(Receiver(host, peer, directory, 0 if reverse else SINK_PORT))
        if reverse:
            stack.enter_context(device.reverse(SINK_PORT, sink.port))
        options.update(sink=host, sinkPort=SINK_PORT, route=sink.route)
    if options["fixture"]:
        fixture = stack.enter_context(Fixture(host, peer, clip, 0 if reverse else SOURCE_PORT))
        if reverse:
            stack.enter_context(device.reverse(SOURCE_PORT, fixture.port))
        options.update(source=host, sourcePort=SOURCE_PORT, sink=host)
    return fixture, sink


def sample(control, fp, times):
    before = time.monotonic_ns()
    result = control.call("status")
    after = time.monotonic_ns()
    result["hostNs"] = (before + after) // 2
    result["rttNs"] = after - before
    events = result.pop("events", [])
    # Keep the full per-frame record. A working hardware latch clock makes
    # repeated global compositor dump requests unnecessary.
    result["latchEvents"] = sum(1 for event in events if event.startswith("t,")
                                and int(event.rsplit(",", 1)[-1]) > 0)
    for event in events:
        times.write(event + "\n")
    times.flush()
    fp.write(json.dumps(result, separators=(",", ":")) + "\n")
    fp.flush()
    return result


def observe(device, control, directory, meta, fixture, sink):
    preview = meta["preview"]
    actions = FAULT_PLAN.copy() if meta["id"] == "E" else []
    launch = time.monotonic()
    first = None
    layer = None
    seen = set()
    last_latch = None
    next_memory = next_surface = next_log = 0
    started_memory = memory(device)
    meta["initial_memory"] = started_memory
    with ExitStack() as files:
        log = files.enter_context((directory / "samples.jsonl").open("w"))
        events = files.enter_context((directory / "events.csv").open("w"))
        surface = files.enter_context((directory / "surface.csv").open("w"))
        resources = files.enter_context((directory / "memory.jsonl").open("w"))
        changes = files.enter_context((directory / "actions.jsonl").open("w"))
        while True:
            current = sample(control, log, events)
            now = time.monotonic()
            if current.get("error") or not current.get("running"):
                meta["error"] = current.get("error", "Test process stopped unexpectedly")
                meta["error_location"] = current.get("location")
                break
            if fixture and fixture.errors or sink and sink.errors:
                meta["error"] = "Local media service error"
                break
            if first is None and current.get("rendered", 0) and (sink is None or sink.first_video is not None):
                first = sink.first_video if sink is not None else now
                meta["first"] = first
                meta["startup_seconds"] = round(first - launch, 3)
                if meta["id"] in ("A", "C", "D"):
                    print("Watching the TV? In another terminal record the picture and TV-only strip with "
                          f"./tools/shield-poc observe --trial {meta['id']} --state <smooth|stuttering|absent> "
                          "--strip <yes|no|unknown>", flush=True)
            if first is None:
                if now - launch > 25:
                    meta["error"] = "Startup timed out"
                    break
                time.sleep(.2)
                continue
            elapsed = now - first
            if current["latchEvents"]:
                last_latch = elapsed
            if elapsed >= meta["seconds"] + meta["warmup"]:
                break
            if elapsed >= next_memory:
                with suppress(RunError):
                    if not meta.get("media_service"):
                        names = [current.get(key, {}).get("name") for key in ("selectedDecoder", "selectedEncoder")]
                        meta["media_service"] = device.media_components(names)
                    data = memory(device)
                    resources.write(json.dumps({"at": round(elapsed, 3), **data}) + "\n")
                    resources.flush()
                next_memory = elapsed + (4 if actions else 15)
            if preview and elapsed >= next_surface and needs_surface_sample(current, elapsed, last_latch):
                with suppress(RunError):
                    if not layer:
                        layer = find_layer(device)
                    if layer:
                        surface_samples(device, layer, seen, surface)
                next_surface = elapsed + 1.7
            while actions and elapsed >= actions[0][0]:
                _, name, params = actions.pop(0)
                if name == "interrupt_rtsp":
                    fixture.interrupt(4)
                elif name == "interrupt_receiver":
                    sink.interrupt(4)
                else:
                    control.call(name, **params)
                    if name == "preview":
                        layer = None
                changes.write(json.dumps({"command": name, **params, "at": time.monotonic() - first,
                                          "received": sink.video_count}) + "\n")
                changes.flush()
            if elapsed >= next_log:
                submitted = current.get("swaps", 0)
                received = sink.video_count if sink else 0
                print(f"{meta['id']} {elapsed:.0f}s  preview={submitted} rx={received} "
                      f"missed={current.get('missed',0)} repeats={current.get('repeats',0)} "
                      f"thermal={current.get('thermal','unknown')}", flush=True)
                next_log = elapsed + (10 if meta["seconds"] < 200 else 60)
            next_time = min(meta["seconds"] + meta["warmup"], elapsed + 1.0)
            if actions:
                next_time = min(next_time, actions[0][0])
            time.sleep(max(0, first + next_time - time.monotonic()))
        meta["end"] = time.monotonic()
        if preview and layer and needs_surface_sample(current, elapsed, last_latch):
            with suppress(RunError):
                surface_samples(device, layer, seen, surface)
        meta["surface_samples"] = len(seen)


def needs_surface_sample(current, elapsed, last_latch):
    """Use the scoped SurfaceFlinger fallback only when EGL latches are unavailable."""
    if not current.get("latchTimeSupported"):
        return True
    return elapsed - (last_latch if last_latch is not None else 0) >= 3


def collect(device, clip, out, trial, seconds, transport, *, track=None, preview=True, encode=True,
            temporary_firewall=False):
    directory = out / trial
    directory.mkdir(mode=0o700)
    meta = {"id": trial, "seconds": seconds, "transport": transport, "preview": preview, "encode": encode,
            "temporary_firewall": temporary_firewall,
            "warmup": 0 if trial in ("E", "smoke") else WARMUP,
            "source": track or {"track": "fixture", "width": 1920, "height": 1080, "audio": "aac"}}
    if shutil.disk_usage(out).free < 4_000_000_000:
        raise RunError("Insufficient space for bounded private capture")
    options = {"fixture": track is None, "encode": encode, "preview": preview,
               "limit": min(4200, seconds + meta["warmup"] + 55)}
    if track:
        if device.verified_apk() != require_canary()["apk_sha256"]:
            raise RunError("The installed G1 APK changed after the canary")
        config = load()
        options.update(source=config["host"], sourcePort=config["port"], path=config["paths"][track["track"]],
                       width=track["width"], height=track["height"], user=config["user"], password=config["password"])
    fixture = sink = None
    started = False
    print(f"Starting {trial} on {transport} for {seconds}s plus {meta['warmup']}s warm-up", flush=True)
    try:
        with ExitStack() as stack:
            fixture, sink = session_options(directory, options, device, stack, clip, meta)
            control = stack.enter_context(device.control())
            meta["probe"] = control.call("probe")
            meta["idle_memory"] = memory(device)
            identity = device.health_start()
            try:
                control.call("start", **options)
                started = True
                observe(device, control, directory, meta, fixture, sink)
            finally:
                try:
                    if started:
                        last = stop_session(control)
                        last.pop("events", None)
                        meta["final"] = last
                        meta["released_memory"] = memory(device)
                finally:
                    with suppress(RunError):
                        meta["health"] = device.health_end(identity)
    except (OSError, ValueError, RunError) as error:
        meta["error"] = str(error) if isinstance(error, RunError) else type(error).__name__
    finally:
        if sink:
            meta.update(captures=sink.captures, receiver_errors=sink.errors, rejected=sink.rejected,
                        bytes=sink.bytes, received=sink.video_count, receiver_tcp=sink.tcp)
        if fixture:
            meta.update(source_epochs=fixture.epochs, rtsp_sessions=fixture.sessions,
                        fixture_errors=fixture.errors, fixture_tcp=fixture.tcp)
        save(directory / "run.json", meta)
    return meta


@contextmanager
def exclusive():
    with (ROOT / ".private/session.lock").open("a") as fp:
        try:
            fcntl.flock(fp, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except BlockingIOError:
            raise RunError("A G1 collection is already active") from None
        yield


def trial_plan(suite, tracks):
    if suite == "smoke":
        return [("smoke", 24, {})]
    if suite == "baseline":
        return [("A", 1800, {}), ("B-preview", 600, {"encode": False}),
                ("B-encode", 600, {"preview": False}), ("B-both", 600, {}), ("E", 165, {})]
    if suite == "faults":
        return [("E", 165, {})]
    if suite == "encode-only":
        return [("B-encode", 600, {"preview": False})]
    if suite == "camera-smoke":
        return [("camera-smoke", 24, {"track": tracks["12"]})]
    trials = []
    for trial, key, seconds in (("C", "12", 3600), ("D", "11", 900)):
        track = tracks.get(key)
        if track and not track.get("error"):
            trials.append((trial, seconds, {"track": track}))
    return trials


def run(args):
    os.umask(0o077)
    (ROOT / ".private").mkdir(mode=0o700, exist_ok=True)
    EVIDENCE.mkdir(mode=0o700, exist_ok=True)
    with exclusive():
        if args.command == "qualify-lan":
            return run_pair(args.temporary_firewall)
        summary, report = _session(args)
        return int(bool(summary.get("error")) or report.get("decision") == "FAIL")


def run_pair(temporary_firewall):
    """One foreground operator command, one APK, two independent LAN reports."""
    from campaign import latest
    from lan_access import manage
    if not CONFIG.is_file():
        raise RunError("Configure the private camera profile before starting the LAN pair")
    Device().lan_ip()
    prepared = build()
    Clip()  # Prepare the synthetic source before the optional local authentication.
    if temporary_firewall:
        manage(close=False)
    failed = False
    try:
        for suite, profile in (("baseline", "fixture"), ("qualification", "instar-private")):
            args = SimpleNamespace(suite=suite, profile=profile, transport="lan", installed=True,
                                   temporary_firewall=False)
            session, report = _session(args, prepared)
            if session.get("error"):
                return 130 if session["error"] == "KeyboardInterrupt" else 1
            failed |= report["decision"] in ("FAIL", "UNVERIFIED")
        print(latest(), flush=True)
        return int(failed)
    finally:
        if temporary_firewall:
            manage(close=True)


def _session(args, prepared=None):
    from analyze import summarize
    when = datetime.now(timezone.utc)
    out = EVIDENCE / (when.strftime("%Y%m%dT%H%M%SZ-") + args.suite)
    out.mkdir(mode=0o700)
    summary = {"started": when.isoformat(), "suite": args.suite, "profile": args.profile,
               "transport": args.transport, "decision": "UNVERIFIED"}
    print("Evidence", out.relative_to(ROOT), flush=True)
    save(out / "session.json", summary)
    try:
        device = Device()
        summary["hardware"] = device.info
        if prepared:
            summary.update(prepared)
        elif args.installed:
            summary["apk_sha256"] = hashlib.sha256(APK.read_bytes()).hexdigest()
            summary["build"] = "Previously built debug APK"
        else:
            summary.update(build())
        if device.install() != summary["apk_sha256"]:
            raise RunError("G1 APK changed during installation")
        summary["installed_sha256_verified"] = True
        clip = Clip()
        tracks = {}
        if args.profile == "instar-private":
            print("Checking the isolated route with fake credentials", flush=True)
            summary["canary"] = challenge(device, clip, args.transport, args.temporary_firewall)
            save(out / "session.json", summary)
            print("Inspecting camera tracks sequentially", flush=True)
            summary["tracks"] = inspect_tracks()
            tracks = {t["track"]: t for t in summary["tracks"]}
            if "12" not in tracks or tracks["12"].get("error"):
                raise RunError("Camera track 12 unavailable. Check the private RTSP profile")
        save(out / "session.json", summary)
        for name, duration, options in trial_plan(args.suite, tracks):
            result = collect(device, clip, out, name, duration, args.transport,
                             temporary_firewall=args.temporary_firewall, **options)
            if result.get("error"):
                print(name, result["error"], flush=True)
                if name in ("smoke", "A") and not result.get("received"):
                    break
            # Collect both camera intervals consecutively before the long
            # offline frame-by-frame analysis. Finalization also runs on abort.
            if args.suite != "qualification":
                summarize(out, final=False)
    except (RunError, OSError, KeyboardInterrupt) as error:
        summary["error"] = str(error) if isinstance(error, RunError) else type(error).__name__
        print(summary["error"], flush=True)
    finally:
        summary["finished"] = datetime.now(timezone.utc).isoformat()
        save(out / "session.json", summary)
        report = summarize(out, final=True)
        print(report, flush=True)
    return summary, report
