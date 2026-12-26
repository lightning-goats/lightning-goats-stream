"""LG1 relay runtime. No publisher or provider traffic from setup or validation."""
from contextlib import ExitStack
import json
import os
from pathlib import Path
import subprocess
import tempfile
import threading
import time

from .egress import Bridge
from .ingress import Gateway
from .history import History
from .nginx import Instance
from .routes import Routes
from .security import load_json, store_private
from .status import IDLE, PublisherStatus, publisher_signal, wireguard_route


def direct_peer(root, local, home):
    """Optional extra media source. HOME alone controls status and provisioning."""
    path = root / "direct.json"
    if not path.exists():
        return None
    try:
        data = load_json(path)
        if set(data) != {"client"} or data["client"] in (local, home):
            raise ValueError("Unexpected client")
        wireguard_route(local, data["client"])
        return data["client"]
    except (ValueError, TypeError, OSError, RuntimeError, subprocess.SubprocessError):
        print("Direct peer unavailable. Retaining the HOME path.", flush=True)
        return None


def ready_to_commit(bridges):
    states = [b.health() for b in bridges.values()]
    return bool(states) and all(s["connected"] and s["publish_hint"] and s["recent_send"] for s in states)


def run_relay(root, module, local, peer, seconds, notes, *, keep=lambda: True):
    wireguard_route(local, peer)
    if (seconds is None and not notes) or (seconds is not None and not 60 <= seconds <= 43200):
        raise ValueError("Invalid session window")
    routes = Routes(root, module)
    targets = routes.check(routes.current())
    if not targets or notes and len(targets) != 2:
        raise ValueError("The selected routes do not support this session")
    client = load_json(root / "publisher.json")
    if set(client) != {"version", "sha256", "paired_at"} or client["version"] != 1:
        raise ValueError("Re-enroll the authorized Shield")
    pending = routes.candidate.is_file()
    with tempfile.TemporaryDirectory(dir=root) as session, ExitStack() as stack:
        permitted = threading.Event()
        bridges = {name: stack.enter_context(Bridge(target, operator_armed=True, permitted=permitted))
                   for name, target in targets.items()}
        pushes = [bridge.target.push(bridge.port) for bridge in bridges.values()]
        relay = stack.enter_context(Instance(session, module, pushes, production=True))
        gateway = stack.enter_context(Gateway(root, local, peer, client["sha256"], relay,
                                               lab=False, seconds=seconds, bridges=bridges, notes=notes, permitted=permitted,
                                               grace=60 if seconds is None and not pending else 0,
                                               direct=direct_peer(root, local, peer) if seconds is None else None))
        if notes:
            def signal():
                if pending and not gateway.ready.is_set():
                    return IDLE
                return publisher_signal(relay, gateway, bridges, notes_armed=not pending)
            monitor = stack.enter_context(PublisherStatus(root, local, peer, signal))
        print("Private LG1 ingress ready. Waiting for physical confirmation on the Shield.", flush=True)
        previous = None
        first = stable = None
        history = History(root) if seconds is None else None
        while time.monotonic() < gateway.until and keep():
            now = time.monotonic()
            if not gateway._server.is_alive() or relay.process.poll() is not None or (notes and not monitor.thread.is_alive()):
                raise RuntimeError("Private relay exited")
            if pending and not gateway.ready.is_set():
                first = stable = None
            if gateway.ready.is_set() and first is None:
                first = now
            if pending and first is not None:
                if gateway.ready.is_set() and ready_to_commit(bridges):
                    if stable is None:
                        stable = now
                    if now - stable >= 5:
                        routes.commit()
                        pending = False
                        print("Candidate accepted after acknowledgements and sustained media.", flush=True)
                else:
                    stable = None
                if pending and now - first > 40:
                    # Fail closed. Never start streaming to an earlier identity without
                    # an operator review and a new deliberate TV start.
                    store_private(root / "hold.json", {"reason": "provider failure"})
                    if routes.active.exists():
                        routes.discard()
                    raise RuntimeError("Candidate did not connect. Retained the previous accepted routes.")
            state = {"armed": True, "publisher": gateway.ready.is_set(), "pending": pending,
                     "reconnecting": gateway.continuity.holding.is_set(),
                     "last_end": {"shield": gateway.last_end,
                                  **{name: bridge.last_end for name, bridge in bridges.items()}},
                     "early_holds": gateway.continuity.early_holds,
                     "holds": gateway.continuity.holds, "resumes": gateway.continuity.resumes,
                     "direct_available": gateway.direct is not None, "direct_checks": gateway.direct_preflights,
                     "notes_permitted": notes and not pending,
                     "outputs": {name: bridge.health() for name, bridge in bridges.items()}}
            if history is not None:
                try:
                    history.sample(gateway, state["outputs"], now, time.time())
                except (OSError, ValueError, TypeError, KeyError, OverflowError):
                    # A damaged optional history must never interrupt forwarding.
                    state["history_error"] = True
            store_private(root / "health.json", dict(state, observed_at=int(time.time())))
            short = (state["publisher"], pending, tuple(b.publishing for b in bridges.values()),
                     state["holds"], state["resumes"], tuple(state["last_end"].values()))
            if short != previous:
                print(json.dumps(state), flush=True)
                previous = short
            time.sleep(1)
    # Only this private instance and its own children have been stopped.
