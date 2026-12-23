"""Temporary LG1-only test inputs, kept outside accepted provider settings."""
import time

from .egress import Target, YOUTUBE
from .security import exclusive, private_dir, load_json, store_private


def trial_key(root, command, data, *, clock=time.time):
    path = private_dir(root) / "test-youtube.json"
    with exclusive(root):
        if command == "youtube-clear":
            path.unlink(missing_ok=True)
        elif command == "youtube-set":
            if set(data) != {"key"}:
                raise ValueError("Unexpected provider fields")
            target = Target("youtube", YOUTUBE, data["key"])
            store_private(path, {"key": target.key, "expires": int(clock()) + 6 * 3600})
        elif command != "youtube-status":
            raise ValueError("Unknown key command")
        if not path.exists():
            return {"youtube": False}
        stored = load_json(path)
        if stored["expires"] <= clock():
            path.unlink()
            return {"youtube": False}
        Target("youtube", YOUTUBE, stored["key"])
        return {"youtube": True}


def current_key(root):
    stored = load_json(root / "test-youtube.json")
    if not time.time() < stored["expires"] <= time.time() + 21600:
        raise ValueError("Expired test key")
    return Target("youtube", YOUTUBE, stored["key"])


def trial(root, net, *, allow_plaintext, emit):
    """One supervised two-minute trial, independent of accepted or pending routes."""
    from contextlib import ExitStack
    from pathlib import Path
    import tempfile
    import sys, select
    from .egress import Bridge
    from .handoff import receive
    from .ingress import Gateway
    from .nginx import Instance
    from .status import PublisherStatus, publisher_signal, IDLE, UNKNOWN

    module = Path(__file__).resolve().parents[1] / "module/ngx_rtmp_module.so"
    if type(allow_plaintext) is not bool:
        raise ValueError("Explicit zap transport decision required")
    local, peer = net["local"], net["peer"]
    with exclusive(root):
        youtube = current_key(root)
        client = load_json(root / "publisher.json")["sha256"]

        def validate(entry):
            allow = allow_plaintext and entry["endpoint"].startswith("rtmp://")
            return Target("zap", entry["endpoint"], entry["key"], allow_plaintext_zap=allow)

        zap = receive(root, net, validate, emit)
        if not module.exists():
            raise ValueError("Missing private nginx module")
        # Keep the monitor available for the three independent offline checks,
        # with the media listener and both provider transports already closed.
        status = lambda: UNKNOWN
        with PublisherStatus(root, local, peer, lambda: status()):
            with tempfile.TemporaryDirectory(dir=root) as work, ExitStack() as stack:
                bridges = {target.name: stack.enter_context(Bridge(target, operator_armed=True))
                           for target in (youtube, zap)}
                pushes = [b.target.push(b.port) for b in bridges.values()]
                instance = stack.enter_context(Instance(work, module, pushes, production=True))
                gateway = stack.enter_context(Gateway(root, local, peer, client, instance, lab=False,
                                             seconds=360, bridges=bridges, notes=True, media_cap=119))
                status = lambda: publisher_signal(instance, gateway, bridges, notes_armed=True)
                emit({"armed": True, "plaintext_zap": not zap.tls, "max_seconds": 119})
                previous = None
                counts = {}
                last = 0
                absent_since = None
                while time.monotonic() < gateway.until:
                    now = time.monotonic()
                    if (not gateway._server.is_alive() or instance.process.poll() is not None or
                            select.select([sys.stdin], [], [], 0)[0]):
                        break
                    sending = gateway.ready.is_set()
                    if gateway.sessions and not sending:
                        absent_since = absent_since or now
                        if now - absent_since > 3:
                            break
                    else:
                        absent_since = None
                    current = (sending, *(b.publishing for b in bridges.values()))
                    if current != previous or now - last > 10:
                        counts = {"video": gateway.video, "audio": gateway.audio, "sessions": gateway.sessions,
                                  "running": sending, "preflights": gateway.preflights,
                                  "elapsed": round(now - gateway.first_publish, 2) if gateway.first_publish else 0,
                                  "received": {k: b.health() for k, b in bridges.items()}}
                        emit(counts)
                        previous, last = current, now
                    time.sleep(.2)
                status = lambda: UNKNOWN
            status = lambda: IDLE
            receipt = {"video": gateway.video, "audio": gateway.audio, "sessions": gateway.sessions,
                       "preflights": gateway.preflights, "failures": gateway.failures,
                       "provider_attempts": {k: b.connections for k, b in bridges.items()},
                       "provider_acceptances": {k: b.accepted for k, b in bridges.items()},
                       "active_seconds": round(gateway.last_packet - gateway.first_publish, 3)
                       if gateway.first_publish and gateway.last_packet else 0}
            if gateway.sessions:
                (root / "test-youtube.json").unlink(missing_ok=True)
            emit({"media_closed": True, **receipt})
            if gateway.sessions:
                # The operator can release this read-only grace period by
                # closing the supervision pipe after HOME confirms retirement.
                select.select([sys.stdin], [], [], 240)
        return {"finished": True, **receipt}
