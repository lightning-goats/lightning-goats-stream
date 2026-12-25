"""Local bootstrap for a single station. Only public certificates may leave a host."""
import json
from pathlib import Path
import socket
import ssl
import subprocess
import time

from .security import (exclusive, local_address, generate_identity, private_dir, store_private,
                       read_private, load_json, server_context, client_context, PORT)
from .status import wireguard_route, PublisherStatus, Detector, DISARMED

BASE = Path.home() / ".lightning-goats-shield"


def addresses():
    data = json.loads(subprocess.run(["ip", "-j", "-d", "addr", "show"], check=True,
                                    capture_output=True, timeout=5).stdout)
    return [(s["local"], device.get("linkinfo", {}).get("info_kind", ""))
            for device in data if "UP" in device.get("flags", [])
            for s in device.get("addr_info", []) if s.get("family") == "inet"]


def wireguard_address():
    found = [ip for ip, kind in addresses() if kind == "wireguard"]
    if len(found) != 1:
        raise ValueError("Expected one active WireGuard address")
    return local_address(found[0], lab=False)


def validate_network(config):
    role = config["role"]
    names = ("local", "peer") + (("lan", "shield") if role == "home" else ())
    if (role not in ("lg1", "home") or set(config) != {"version", "role", *names}
            or type(config["version"]) is not int or config["version"] != 1):
        raise ValueError("Invalid network configuration")
    if len({local_address(config[n], lab=False) for n in names}) != len(names):
        raise ValueError("Expected distinct addresses")
    wireguard_route(config["local"], config["peer"])
    if role == "home" and not any(ip == config["lan"] and kind != "wireguard" for ip, kind in addresses()):
        raise ValueError("Unknown HOME interface")
    return config


def certificate(raw, ip):
    raw = raw.encode("ascii")
    if (raw.count(b"-----BEGIN") != 1 or b"PRIVATE" in raw or len(raw) > 3200 or
            not raw.startswith(b"-----BEGIN CERTIFICATE-----\n") or
            not raw.endswith(b"-----END CERTIFICATE-----\n")):
        raise ValueError("Invalid peer certificate")
    der = ssl.PEM_cert_to_DER_cert(raw.decode("ascii"))
    if not 200 <= len(der) <= 2048:
        raise ValueError("Invalid peer certificate size")
    subprocess.run(["openssl", "x509", "-checkend", "120", "-noout"], check=True,
                   input=raw, capture_output=True, timeout=4)
    check = subprocess.run(["openssl", "x509", "-checkip", ip, "-noout"], check=True,
                           input=raw, capture_output=True, timeout=4)
    if b"does match certificate" not in check.stdout:
        raise ValueError("Wrong certificate identity")
    return raw


def configure(root, role, net):
    validate_network(net)
    if net["role"] != role:
        raise ValueError("Role mismatch")
    home = role == "home"
    with exclusive(root):
        config = root / "network.json"
        if config.exists():
            if net != load_json(config):
                raise ValueError("Network configuration changed")
        else:
            generate_identity(root, net["local"], observer=home)
            store_private(config, net)
        own = root / ("observer.pem" if home else "gateway.pem")
        card = certificate(read_private(own).decode("ascii"), net["local"])
        return {"cert": card.decode("ascii")}


def pin(root, net, peer):
    checked = certificate(peer, net["peer"])
    with exclusive(root):
        other = root / ("gateway.pem" if net["role"] == "home" else "observer.pem")
        if other.exists():
            if read_private(other) != checked:
                raise ValueError("Refusing to replace an existing trust anchor")
        else:
            store_private(other, checked)
    return {"pinned": True}


def probe_server(root, net, ready):
    """Test the two assigned ports without a publisher, provider routes or signer."""
    local, peer = net["local"], net["peer"]
    ctx = server_context(root)
    ctx.verify_mode = ssl.CERT_REQUIRED
    ctx.load_verify_locations(cadata=read_private(root / "observer.pem").decode("ascii"))
    with exclusive(root), PublisherStatus(root, local, peer, lambda: DISARMED), socket.socket() as listener:
        listener.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
        listener.bind((local, PORT))
        listener.settimeout(.35)
        listener.listen(1)
        ready({"ready": True})
        until = time.monotonic() + 20
        served = False
        while time.monotonic() < until:
            try:
                client, remote = listener.accept()
            except TimeoutError:
                continue
            with client:
                if remote[0] != peer:
                    continue
                client.settimeout(3)
                try:
                    with ctx.wrap_socket(client, server_side=True) as tls:
                        if tls.recv(12) == b"STATION-PING":
                            tls.sendall(b"STATION-PONG")
                            served = True
                            break
                except OSError:
                    continue
        return {"pong": served}


def probe_client(root, net):
    local, edge = net["local"], net["peer"]
    ctx = client_context(root / "gateway.pem")
    ctx.load_cert_chain(root / "observer.pem", root / "observer.key")
    result = {}
    try:
        result["detection"] = Detector(root, local, edge).read() == DISARMED
    except (OSError, ValueError, EOFError) as problem:
        result["detection"] = type(problem).__name__
    try:
        with socket.create_connection((edge, PORT), 4, source_address=(local, 0)) as raw, \
                ctx.wrap_socket(raw, server_hostname=edge) as tls:
            tls.sendall(b"STATION-PING")
            result["ingress"] = tls.recv(12) == b"STATION-PONG"
    except (OSError, ValueError, EOFError) as problem:
        result["ingress"] = type(problem).__name__
    return result


def dispatch(role, action, data, ready):
    if role not in ("lg1", "home"):
        raise ValueError("Bad station role")
    if action == "address":
        return {"wireguard": wireguard_address()}
    root = private_dir(BASE) / ("private-" + role)
    root.mkdir(mode=0o700, exist_ok=True)
    private_dir(root)
    if role == "lg1" and action in ("youtube-status", "youtube-set", "youtube-clear"):
        from .trial import trial_key
        return trial_key(root, action, data)
    if role == "lg1" and action == "history" and not data:
        from .history import recent
        records = recent(root)
        for offset in range(0, len(records), 30):
            ready({"rows": records[offset:offset+30]})
        return {"count": len(records)}
    if role == "lg1" and action in ("station-status", "youtube-save", "release", "disarm"):
        from .station_service import operate
        return operate(root, action, data)
    if role == "home" and action == "monitor-status" and not data:
        from .station_service import monitor_status
        return monitor_status(root)
    if action == "configure":
        return configure(root, role, data)
    net = validate_network(load_json(root / "network.json"))
    if net["role"] != role:
        raise ValueError("Wrong station role")
    if action == "install-station" and not data:
        from .install_station import install
        return install(role)
    if action == "pin":
        return pin(root, net, data["cert"])
    if role == "home" and action == "public-status" and not data:
        from .home_job import public_status
        return public_status(root, Path(__file__).resolve().parents[1])
    if role == "home" and action in ("signer-check", "account-check", "deliver-test", "watch-test") and not data:
        from .home_job import execute
        job = {"signer-check": "check", "account-check": "account",
               "deliver-test": "deliver", "watch-test": "watch"}[action]
        return execute(root, Path(__file__).resolve().parents[1], job, ready)
    if action == "temporary-test-access" and data == {"seconds": 1200}:
        from .access import supervise
        return supervise(root, net, ready)
    if role == "lg1" and action == "probe":
        return probe_server(root, net, ready)
    if role == "home" and action == "probe":
        return probe_client(root, net)
    if role == "home" and action == "passage" and data == {"minutes": 15}:
        import select, sys
        from .passage import Passage
        with exclusive(root, "passage"), Passage(net["lan"], net["shield"], net["local"], net["peer"]) as path:
            ready({"ready": True})
            select.select([sys.stdin], [], [], 900)
        return {"closed": True, "accepted": path.accepted, "errors": path.failures}
    if role == "lg1" and action == "enroll" and not data:
        from .security import enrollment_code, serve_enrollment
        with exclusive(root):
            if (root / "publisher.json").exists():
                raise ValueError("Already paired")
            code = enrollment_code()
            success = serve_enrollment(root, net["local"], net["peer"], code,
                                       ready=lambda _: ready({"invitation": code}))
            return {"paired": success}
    if role == "lg1" and action == "trial" and set(data) == {"plaintext_zap", "duration"} and data["duration"] == 119:
        from .trial import trial
        return trial(root, net, allow_plaintext=data["plaintext_zap"], emit=ready)
    raise ValueError("Unknown operator command")
