#!/usr/bin/env python3
"""Operator-local CLI. No listeners, credentials or network checks during 'check'."""
import argparse
from contextlib import ExitStack
import getpass
import hashlib
import json
import os
from pathlib import Path
import shutil
import signal
import subprocess
import sys
import tempfile
import time

from relay.security import (exclusive, generate_identity, load_json, local_address, private_dir, read_private,
                            store_private, enrollment_code, serve_enrollment)
from relay.link import validate_network as network

BUNDLE = Path(__file__).resolve().parent
BASE = Path.home() / ".lightning-goats-shield"
MODULE = BUNDLE / "module" / "ngx_rtmp_module.so"


def integrity():
    manifest = json.loads((BUNDLE / "manifest.json").read_bytes())
    if manifest["role"] not in ("home", "lg1"):
        raise ValueError("Unknown bundle")
    for name, digest in manifest["sha256"].items():
        path = BUNDLE / name
        if path.is_symlink() or not path.resolve().is_relative_to(BUNDLE) or hashlib.sha256(path.read_bytes()).hexdigest() != digest:
            raise ValueError("Bundle integrity check failed")
    return manifest["role"]


def check(role):
    info = {"role": role, "hashes": "ok", "activated": False, "uses_credentials": False}
    for file in BUNDLE.rglob("*.py"):
        compile(file.read_bytes(), str(file), "exec")
    for tool in ("ip", "openssl"):
        if not shutil.which(tool):
            raise ValueError("Missing local tool")
    if role == "lg1":
        from relay.nginx import Instance
        from relay.egress import Target
        import relay.edge
        from relay.continuity import slate_frames
        slate_frames()
        with tempfile.TemporaryDirectory(dir=BUNDLE.parent) as tmp:
            mock = [Target(n, "rtmps://127.0.0.1:43003/g1-laboratory", "disabled-test-value",
                           lab=True).push(43004+i) for i, n in enumerate(("youtube", "zap"))]
            Instance(Path(tmp), MODULE, mock)
            info["isolated_nginx_syntax"] = "ok"
    else:
        from relay.watcher import load_zap
        from relay.passage import Passage
        zap = load_zap(BUNDLE)
        if zap.is_publishing(b"<rtmp/>") or not zap.is_publishing(
            b"<rtmp><application><name>local</name><live><stream><name>lightning-goats</name>"
            b"<publishing/></stream></live></application></rtmp>"):
            raise RuntimeError("Publisher parser failed")
        subprocess.run(["bash", "-n", BUNDLE / "watch/nostr-stream"],
                       stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL, check=True, timeout=3)
        # --version reads no credentials, network state or customer settings.
        lookup = subprocess.run([BUNDLE / "watch/yt-dlp", "--ignore-config", "--no-plugin-dirs", "--version"],
                                env={"PATH": "/usr/bin:/bin", "PYTHONDONTWRITEBYTECODE": "1"},
                                stdin=subprocess.DEVNULL, capture_output=True, check=True, timeout=12)
        if lookup.stdout.strip() != b"2026.12.12":
            raise RuntimeError("Unexpected lookup version")
        info.update(lookup="2026.12.12", publisher_parser="ok", watcher_syntax="ok",
                    local_nak=os.access(Path.home() / ".local/bin/nak", os.X_OK),
                    node=bool(shutil.which("node")))
    print(json.dumps(info))


def prompt(label):
    return getpass.getpass(label + " (hidden)  ").strip()


def confirm(label):
    if input(label + " [y/N] ").strip().lower() != "y":
        raise SystemExit("Cancelled")


def initialize(root, role):
    if (root / "network.json").exists():
        raise ValueError("Network already initialized")
    config = {"version": 1, "role": role, "local": prompt("This host's WireGuard IPv4"),
              "peer": prompt("Other host's WireGuard IPv4")}
    if role == "home":
        config.update(lan=prompt("HOME LAN IPv4"), shield=prompt("Shield LAN IPv4"))
    network(config)
    confirm(f"Generate a private TLS identity here for {role.upper()}?")
    generate_identity(root, config["local"], observer=role == "home")
    store_private(root / "network.json", config)
    print("Identity ready. Exchange and verify the two public certificates before use.")


def edit(routes):
    from relay.routes import redacted, update
    config = routes.current()
    print(json.dumps(redacted(config)))
    name = input("Choose youtube or zap  ").strip().lower()
    if name not in ("youtube", "zap"):
        raise ValueError("Unknown destination")
    action = input("Choose enable, disable or clear  ").strip().lower()
    if action == "clear":
        confirm(f"Forget the {name} key in the next revision?")
        candidate = update(config, name, enabled=False, clear=True)
    elif action in ("enable", "disable"):
        endpoint = prompt("Advertised zap.stream ingest, blank preserves") if name == "zap" else ""
        plain = (endpoint or config[name]["endpoint"]).startswith("rtmp://")
        if plain:
            confirm("The provider leg would send media and its key in plaintext. Explicitly accept this risk?")
        candidate = update(config, name, enabled=action == "enable", endpoint=endpoint,
                           replacement=prompt("Replacement key, blank preserves"), allow_plaintext=plain)
    else:
        raise ValueError("Unknown edit")
    print(json.dumps(redacted(candidate)))
    confirm("Stage this change for the next supervised run?")
    routes.stage(candidate)
    if not any(state["enabled"] for state in redacted(candidate).values()):
        routes.commit()
        print("Both outputs disarmed.")
    else:
        print("Syntax checked. Pending successful connections on next supervised start.")


def run(args, role):
    if args.command == "check":
        return check(role)
    if not sys.stdin.isatty():
        raise ValueError("Use a private interactive terminal")
    root = private_dir(BASE) / ("private-" + role)
    root.mkdir(mode=0o700, exist_ok=True)
    private_dir(root)
    if args.command == "init":
        with exclusive(root):
            return initialize(root, role)
    net = network(load_json(root / "network.json"))
    if net["role"] != role or not 1 <= args.minutes <= 720:
        raise ValueError("Invalid station role or time window")
    local, peer = net["local"], net["peer"]
    seconds = args.minutes * 60
    if role == "home":
        if args.command == "signer-profile":
            from relay.announcement import onboard
            from relay.home_job import provision, credential_name
            from relay.watcher import load_zap
            import re
            import warnings
            with exclusive(root, "watcher"), warnings.catch_warnings():
                warnings.simplefilter("error", getpass.GetPassWarning)
                public = prompt("Verified public signer identity in hex")
                approved = prompt("Allowlisted public client identity in hex")
                for identity in (public, approved):
                    if not re.fullmatch("[0-9a-f]{64}", identity):
                        raise ValueError("Use only the two public identities")
                relays = prompt("Approved public signer relay URLs, space separated").split()
                if not relays or not set(relays) <= set(load_zap(BUNDLE).RELAYS):
                    raise ValueError("Select relays from the pinned signer list")
                client = credential_name(prompt("Existing systemd encrypted credential basename"))
                digest = hashlib.sha256((Path.home() / ".local/bin/nak").read_bytes()).hexdigest()
                print("Installed nak SHA-256", digest)
                confirm("Do both public identities, the approved client and verified nak binary match?")
                onboard(root, {"public": public, "approved": approved, "relays": relays, "nak": digest})
                provision(root, client)
                print("HOME public profile saved. No credential loaded or service activated.")
        elif args.command == "passage":
            from relay.passage import Passage
            with exclusive(root, "passage"), Passage(net["lan"], net["shield"], local, peer) as path:
                print("Encrypted Shield pass-through ready. Ctrl+C stops it.", flush=True)
                until = time.monotonic() + seconds
                while time.monotonic() < until and not path.failed:
                    time.sleep(.5)
        elif args.command == "watch":
            from relay.watcher import run_watcher
            confirm("Authorize real Nostr signing, provider metadata updates and public posts from HOME?")
            with exclusive(root, "watcher"):
                run_watcher(root, BUNDLE, local, peer, seconds)
        else:
            raise ValueError("Wrong HOME command")
        return
    from relay.routes import Routes, redacted
    with exclusive(root):
        routes = Routes(root, MODULE)
        if args.command == "edit":
            edit(routes)
        elif args.command == "show":
            print(json.dumps({"active": redacted(routes.current(False)), "pending": routes.candidate.exists(),
                              "next": redacted(routes.current()), "paired": (root / "publisher.json").is_file()}))
        elif args.command == "discard":
            confirm("Discard the candidate configuration?")
            routes.discard()
        elif args.command == "restore":
            confirm("Restore the previous accepted destinations while disarmed?")
            routes.restore()
        elif args.command == "revoke":
            confirm("Revoke the currently paired Shield?")
            (root / "publisher.json").unlink(missing_ok=True)
        elif args.command == "enroll":
            if (root / "publisher.json").exists():
                confirm("Replace the previously paired Shield after successful enrollment?")
            code = enrollment_code()
            with open("/dev/tty", "w") as console:
                print("One-use enrollment code, valid for two minutes", code, file=console, flush=True)
            if not serve_enrollment(root, local, peer, code):
                raise RuntimeError("Enrollment expired")
            print("Paired. Publishing is still off.")
        elif args.command == "serve":
            from relay.edge import run_relay
            print(json.dumps(redacted(routes.current())))
            confirm("Arm these provider routes for a real broadcast after confirmation on the TV?")
            if args.notes:
                confirm("Allow HOME to act on this status and publish public notes?")
            try:
                run_relay(root, MODULE, local, peer, seconds, args.notes)
            finally:
                store_private(root / "health.json", {"publisher": False, "armed": False, "observed_at": int(time.time())})
        else:
            raise ValueError("Wrong LG1 command")


def main():
    os.umask(0o077)
    role = integrity()
    if len(sys.argv) == 3 and sys.argv[1] == "service":
        from relay.station_service import run as service
        return service(role, sys.argv[2])
    commands = ("check", "init") + (("passage", "watch", "signer-profile") if role == "home" else
               ("edit", "show", "discard", "restore", "enroll", "revoke", "serve"))
    parser = argparse.ArgumentParser(description=f"Lightning Goats Stream | {role.upper()}")
    parser.add_argument("command", choices=commands)
    parser.add_argument("--minutes", type=int, default=60)
    parser.add_argument("--notes", action="store_true", help="Allow the independently authorized HOME watcher")
    args = parser.parse_args()
    if args.notes and args.command != "serve":
        parser.error("Only the relay can arm its signal")
    signal.signal(signal.SIGTERM, signal.default_int_handler)
    run(args, role)


if __name__ == "__main__":
    try:
        main()
    except KeyboardInterrupt:
        sys.exit(130)
    except Exception as error:
        # Never echo exception strings, config, subprocess output or paths.
        sys.exit("Station command failed (" + type(error).__name__ + "). Check the private profile and runbook.")
