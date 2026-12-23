"""Supervised production services. Boot and restart always return to standby."""
import json
import os
from pathlib import Path
import signal
import time

from .security import exclusive, load_json, private_dir, store_private
from .status import IDLE, PublisherStatus
from .link import validate_network

BUNDLE = Path(__file__).resolve().parents[1]
MODULE = BUNDLE / "module/ngx_rtmp_module.so"
RUNTIME = Path("/run/lightning-goats-relay")


def monitor_status(root):
    record = load_json(root / "monitor.json")
    return {"fresh": 0 <= time.time() - record["observed_at"] < 60,
            "authoritative": record["signal"] in ("idle", "live"),
            "live": record["signal"] == "live", "notes": bool(record["notes"]),
            "goal": bool(record["goal"]), "synced": bool(record["synced"]),
            "error": "category" in record}


def stage_route(root, name, key, endpoint=""):
    from .routes import Routes, update
    routes = Routes(root, MODULE)
    before = routes.current()
    updated = update(before, name, enabled=True, endpoint=endpoint, replacement=key,
                     allow_plaintext=endpoint.startswith("rtmp://"))
    if updated != before:
        routes.stage(updated)
    else:
        routes.check(before)


def route_handler(root):
    from .handoff import HEADER, OK
    from .rtmp import read
    def receive(prefix, stream, conn):
        if not HEADER.startswith(prefix) or prefix + read(stream, len(HEADER)-len(prefix)) != HEADER:
            return
        size = int.from_bytes(read(stream, 2), "big")
        if not 1 <= size <= 1024:
            return
        fields = json.loads(read(stream, size))
        if (type(fields) is not dict or set(fields) != {"key", "endpoint"} or
                not all(isinstance(x, str) and x for x in fields.values())):
            return
        with exclusive(root):
            if (RUNTIME / "window.json").exists():
                return
            stage_route(root, "zap", fields["key"], fields["endpoint"])
        conn.sendall(OK)
    return receive


def operate(root, action, data):
    from .routes import Routes, redacted
    runtime = private_dir(RUNTIME)
    request = runtime / "window.json"
    if action == "disarm" and not data:
        request.unlink(missing_ok=True)
        return {"requested": False}
    routes = Routes(root, MODULE)
    if action == "station-status" and not data:
        status = redacted(routes.current())
        health = load_json(root / "health.json") if (root / "health.json").exists() else {}
        return {"paired": (root / "publisher.json").is_file(),
                "pending": routes.candidate.is_file(), "requested": request.exists(),
                "fresh": 0 <= time.time() - health.get("observed_at", 0) < 15,
                "publisher": bool(health.get("publisher")), "armed": bool(health.get("armed")),
                "youtube": status["youtube"]["enabled"], "zap": status["zap"]["enabled"],
                "plaintext_zap": status["zap"]["transport"] == "PLAINTEXT"}
    with exclusive(root):
        if request.exists():
            raise ValueError("Disarm first")
        if action == "youtube-save" and set(data) == {"key"}:
            if not isinstance(data["key"], str) or not data["key"]:
                raise ValueError("A replacement key is required")
            stage_route(root, "youtube", data["key"])
            return {"saved": True}
        if action == "arm" and set(data) == {"minutes"}:
            minutes = data["minutes"]
            if type(minutes) is not int or not 2 <= minutes <= 720:
                raise ValueError("Invalid supervised duration")
            if set(routes.check(routes.current())) != {"youtube", "zap"}:
                raise ValueError("Both providers required")
            load_json(root / "publisher.json")
            store_private(request, {"end": time.monotonic() + minutes * 60})
            return {"requested": True}
    raise ValueError("Unsupported operation")


def standby(root, net):
    from .edge import run_relay
    request = private_dir(RUNTIME) / "window.json"
    request.unlink(missing_ok=True)
    local, peer = net["local"], net["peer"]
    while True:
        with PublisherStatus(root, local, peer, lambda: IDLE, route=route_handler(root)) as status:
            while not request.exists():
                if not status.thread.is_alive():
                    raise RuntimeError("Status listener stopped")
                store_private(root / "health.json", {"armed": False, "publisher": False,
                                                     "observed_at": int(time.time())})
                time.sleep(2)
        try:
            with exclusive(root):
                remaining = int(load_json(request)["end"] - time.monotonic())
                run_relay(root, MODULE, local, peer, remaining, True, keep=request.exists)
        finally:
            request.unlink(missing_ok=True)


def run(role, job):
    if os.getuid() == 0:
        raise ValueError("Refusing root service")
    os.umask(0o077)
    signal.signal(signal.SIGTERM, signal.default_int_handler)
    root = private_dir(Path.home() / ".lightning-goats-shield" / ("private-" + role))
    net = validate_network(load_json(root / "network.json"))
    if net["role"] != role:
        raise ValueError("Wrong station")
    if role == "lg1" and job == "relay":
        return standby(root, net)
    if role == "home" and job == "passage":
        from .passage import Passage
        with exclusive(root, "passage"), Passage(net["lan"], net["shield"], net["local"], net["peer"]) as path:
            while path.thread.is_alive() and not path.failed:
                time.sleep(2)
            raise RuntimeError("Passage stopped")
    if role == "home" and job == "announcer":
        from .announcement import prepare, watch_trial
        with exclusive(root, "watcher"):
            watch_trial(root, BUNDLE, *prepare(root, BUNDLE), continuous=True)
        return
    raise ValueError("Unknown service")
