"""Private operator laptop. Fixed SSH tasks, no server agent or credential export."""
import argparse
from contextlib import contextmanager
from datetime import datetime, timezone
import getpass
import hashlib
import io
import json
import os
from pathlib import Path
import re
import select
import shlex
import subprocess
import sys
import tarfile
import warnings

from device import ROOT, Device, RunError
from relay.security import PORT, load_json, local_address, store_private
from stage_bundle import build

PRIVATE = ROOT / ".private"
CONFIG = PRIVATE / "stream-hosts.json"
ROLES = ("lg1", "home")

# The fixed loader verifies this release against the laptop's manifest before
# importing it. Only a small action name and public digests appear in argv.
LOADER = """
import json, sys, os, hashlib, stat
from pathlib import Path
os.umask(0o077)
def emit(v):
 print(json.dumps(v),flush=True)
try:
 name, expected, action = sys.argv[1:]
 folder = Path.home()/'.lightning-goats-shield/staging'/name
 version = (folder/'manifest.json').read_bytes()
 if hashlib.sha256(version).hexdigest() != expected: raise ValueError()
 manifest = json.loads(version)
 for p in (folder.parent.parent,folder.parent,folder):
  if p.is_symlink() or p.stat().st_mode & 63 or p.stat().st_uid!=os.getuid(): raise PermissionError()
 for filename, checksum in manifest['sha256'].items():
  f=folder/filename
  if f.resolve()!=f or not f.is_file() or hashlib.sha256(f.read_bytes()).hexdigest()!=checksum: raise ValueError()
 sys.path.insert(0,str(folder))
 from relay.link import dispatch
 data=json.loads(sys.stdin.buffer.readline(8192))
 emit(dispatch(manifest['role'],action,data,emit))
except Exception as problem:
 emit({'failed':type(problem).__name__})
 sys.exit(1)
"""


def name(value):
    if not isinstance(value, str) or not re.fullmatch(r"[A-Za-z0-9][A-Za-z0-9.-]{0,120}", value):
        raise RunError("Expected a configured SSH alias or hostname")
    return value


def hosts():
    data = load_json(CONFIG)
    if set(data) != {"lg1", "home", "lan"} or name(data["lg1"]) == name(data["home"]):
        raise RunError("Invalid station settings")
    local_address(data["lan"], lab=False)
    return data


def setup():
    if CONFIG.exists():
        raise RunError("Station targets already set")
    settings = {"lg1": name(secret("LG1 SSH name")), "home": name(secret("HOME SSH name")),
                "lan": local_address(secret("HOME LAN IPv4"), lab=False)}
    if settings["lg1"] == settings["home"]:
        raise RunError("Two hosts are required")
    store_private(CONFIG, settings)


def ssh(role, remote):
    if role not in ROLES:
        raise RunError("Unexpected station role")
    return ["ssh", "-T", "-o", "BatchMode=yes", "-o", "ConnectTimeout=7",
            "-o", "StrictHostKeyChecking=yes", "-o", "ForwardAgent=no", "-o", "ClearAllForwardings=yes",
            "-o", "PermitLocalCommand=no", "-o", "LogLevel=ERROR", hosts()[role], shlex.join(remote)]


def bundle(role, digest):
    if role not in ROLES or not isinstance(digest, str) or not re.fullmatch("[0-9a-f]{64}", digest):
        raise RunError("Invalid station bundle identifier")
    data = (PRIVATE / "bundles" / f"{role}-{digest}.tar").read_bytes()
    if hashlib.sha256(data).hexdigest() != digest:
        raise RunError("Local bundle digest mismatch")
    return data


def stage(role):
    digest = build(role)
    payload = bundle(role, digest)
    receiver = Path(__file__).with_name("stage_bundle.py").read_text()
    result = subprocess.run(ssh(role, ["python3", "-B", "-I", "-c", receiver, role, "--receive", digest]),
                            input=payload, capture_output=True, timeout=55)
    if result.returncode:
        raise RunError(f"{role.upper()} SSH staging or offline checks failed")
    records = [json.loads(x) for x in result.stdout.splitlines()]
    if (len(records) != 2 or records[0] != {"staged": role+"-"+digest[:16], "sha256": digest}
            or records[1].get("role") != role or records[1].get("hashes") != "ok"
            or records[1].get("activated") is not False or records[1].get("uses_credentials") is not False):
        raise RunError("Unexpected staging response")
    store_private(PRIVATE / (role + "-release.json"), {"sha256": digest})
    write_evidence(f"stage-{role}-{digest[:16]}", {"checks": records, "exit_code": 0})
    print(role.upper(), "offline check passed", digest[:16], flush=True)


def write_evidence(label, values):
    from run_g1 import save
    from relay.security import private_dir
    evidence = ROOT / "evidence"
    evidence.mkdir(mode=0o700, exist_ok=True)
    save(private_dir(evidence) / (label+".json"), {"utc": datetime.now(timezone.utc).isoformat(), **values})


def remote(role, action):
    digest = load_json(PRIVATE / (role + "-release.json"))["sha256"]
    data = bundle(role, digest)
    with tarfile.open(fileobj=io.BytesIO(data), mode="r:") as tar:
        manifest = tar.extractfile("manifest.json").read()
    checksum = hashlib.sha256(manifest).hexdigest()
    return ssh(role, ["python3", "-B", "-I", "-c", LOADER, role + "-" + digest[:16], checksum, action])


def receive(proc, timeout=15):
    if not select.select([proc.stdout], [], [], timeout)[0]:
        raise RunError("Timed out waiting for the station")
    line = proc.stdout.readline(16384)
    if not line.endswith(b"\n"):
        raise RunError("Station did not return a result")
    data = json.loads(line)
    if type(data) is not dict or data.get("failed"):
        label = data.get("failed") if isinstance(data, dict) else None
        known = ("ValueError", "TimeoutError", "PermissionError", "RuntimeError", "CalledProcessError",
                 "SSLError", "FileNotFoundError", "ConnectionRefusedError", "BlockingIOError", "OSError")
        raise RunError("Station rejected the request" + (f" ({label})" if label in known else ""))
    return data


@contextmanager
def session(role, action, data=None):
    proc = subprocess.Popen(remote(role, action), stdin=subprocess.PIPE, stdout=subprocess.PIPE,
                            stderr=subprocess.DEVNULL, bufsize=0)
    try:
        proc.stdin.write(json.dumps(data or {}).encode() + b"\n")
        yield proc
    finally:
        proc.stdin.close()
        try:
            proc.wait(timeout=6)
        except subprocess.TimeoutExpired:
            proc.terminate()
            proc.wait(timeout=5)
        proc.stdout.close()


def invoke(role, command, data=None, *, timeout=15):
    with session(role, command, data) as proc:
        answer = receive(proc, timeout)
        if proc.wait(timeout=5) != 0:
            raise RunError("Station command did not complete")
        return answer


def connect():
    info = hosts()
    shield = Device().lan_ip()
    addresses = {role: local_address(invoke(role, "address")["wireguard"], lab=False) for role in ROLES}
    if len({*addresses.values(), shield, info["lan"]}) != 4:
        raise RunError("Station addresses must be distinct")
    cards = {}
    for role, other in (ROLES, ROLES[::-1]):
        net = {"role": role, "version": 1, "local": addresses[role], "peer": addresses[other]}
        if role == "home":
            net.update(lan=info["lan"], shield=shield)
        cards[role] = invoke(role, "configure", net)
        if set(cards[role]) != {"cert"}:
            raise RunError("Bad public certificate response")
    for role, other in (ROLES, ROLES[::-1]):
        if invoke(role, "pin", cards[other]) != {"pinned": True}:
            raise RunError("Pinning failed")
    import base64
    import ssl
    der = ssl.PEM_cert_to_DER_cert(cards["lg1"]["cert"])
    store_private(PRIVATE / "relay-public.json", {"version": 1, "address": addresses["lg1"],
                                                    "port": PORT, "cert": base64.b64encode(der).decode()})
    print("Both certificates pinned. Private keys stayed on their own hosts.", flush=True)
    probe()


def probe():
    with session("lg1", "probe") as peer:
        if receive(peer) != {"ready": True}:
            raise RunError("LG1 private test listener failed")
        reply = invoke("home", "probe", timeout=18)
        accepted = {True, False, "TimeoutError", "ConnectionRefusedError", "ConnectionResetError",
                    "SSLError", "SSLCertVerificationError", "ValueError", "OSError", "EOFError"}
        if set(reply) != {"detection", "ingress"} or not all(x in accepted for x in reply.values()):
            raise RunError("Unexpected test response")
        print("WireGuard port checks", reply, flush=True)
        pong = receive(peer, 24)
        result = dict(**reply, lg1=pong.get("pong") is True)
        write_evidence("stream-path", {"media": False, "signing": False, **result})
        if not all(v is True for v in result.values()):
            raise RunError("The private test path is incomplete")


def secret(field):
    if not sys.stdin.isatty() or not sys.stdout.isatty():
        raise RunError("Please use a private terminal")
    with warnings.catch_warnings():
        warnings.simplefilter("error", getpass.GetPassWarning)
        return getpass.getpass(field + " (hidden)  ").strip()


def youtube(action):
    data = {}
    if action == "youtube-set":
        from relay.egress import Target, YOUTUBE
        key = secret("YouTube test stream key")
        Target("youtube", YOUTUBE, key)
        data["key"] = key
    if action == "youtube-clear" and (not sys.stdin.isatty() or
            input("Clear the temporary LG1 test key? [y/N] ").lower() != "y"):
        raise RunError("Cancelled")
    answer = invoke("lg1", action, data)
    if answer == {"youtube": True}:
        print("Test key ready on LG1. No broadcast started.")
    elif answer == {"youtube": False}:
        print("No current YouTube test key on LG1.")
    else:
        raise RunError("Unknown key state")


def state():
    edge = invoke("lg1", "station-status")
    home = invoke("home", "monitor-status")
    for data, keys in ((edge, "paired pending held fresh publisher armed youtube zap plaintext_zap"),
                       (home, "fresh authoritative live notes goal synced error")):
        if data is edge and "reconnecting" in data:
            keys += " reconnecting"
        if set(data) != set(keys.split()) or not all(type(v) is bool for v in data.values()):
            raise RunError("Unexpected station status")
    print("LG1", edge, flush=True)
    print("HOME", home, flush=True)
    return edge, home


def provider_status():
    report = invoke("home", "public-status", timeout=45)
    if (set(report) != {"youtube", "zap", "pending"} or type(report["pending"]) is not bool or
            report["youtube"] not in ("OFFLINE", "not_live", "post_live", "was_live", "is_live", "is_upcoming", "unknown")
            or report["zap"] not in ("unknown", "is_live", "no_live_event")):
        raise RunError("Unknown provider status")
    print("Discovery", report, flush=True)
    return (report["youtube"] in ("OFFLINE", "not_live", "post_live", "was_live") and
            report["zap"] == "no_live_event" and not report["pending"])


def permanent(command):
    import time
    if command == "status":
        state()
    elif command == "history":
        from relay.history import COLUMNS, valid
        records = []
        with session("lg1", "history") as job:
            while True:
                batch = receive(job)
                if batch == {"count": len(records)}:
                    break
                chunk = batch.get("rows")
                if (not isinstance(chunk, list) or not 1 <= len(chunk) <= 30 or
                        len(records) + len(chunk) > 1440 or not all(map(valid, chunk))):
                    raise RunError("Unexpected performance data")
                records.extend(chunk)
            if job.wait(timeout=5):
                raise RunError("History read failed")
        print(",".join(COLUMNS))
        for row in records:
            print(",".join(map(str, row)))
    elif command == "public-status":
        if not provider_status():
            raise RunError("Review existing or uncertain provider activity")
    elif command == "youtube-save":
        from relay.egress import Target, YOUTUBE
        key = secret("Permanent LG1 YouTube stream key")
        Target("youtube", YOUTUBE, key)
        if invoke("lg1", command, {"key": key}) != {"saved": True}:
            raise RunError("Key staging failed")
        print("YouTube key saved privately on LG1. Publishing remains off.")
    elif command in ("sync-zap", "signer-check"):
        from relay.home_job import valid_event
        expected = "delivery_confirmed" if command == "sync-zap" else "client_verified"
        with session("home", "deliver-test" if command == "sync-zap" else command) as job:
            done = False
            while True:
                event = receive(job, 85)
                if event == {"completed": True}:
                    break
                if not valid_event(event):
                    raise RunError("Invalid HOME response")
                print("HOME", event, flush=True)
                done |= event["step"] == expected
            if not done or job.wait(timeout=5):
                raise RunError("HOME did not complete the operation")
    elif command in ("release", "disarm"):
        hold = command == "disarm"
        if not hold:
            edge, home = state()
            if not edge["held"] or edge["publisher"] or not edge["fresh"] or not provider_status():
                raise RunError("Review the maintenance hold and existing activity")
        if invoke("lg1", command) != {"held": hold}:
            raise RunError("Station request failed")
        for _ in range(8):
            time.sleep(2)
            status = invoke("lg1", "station-status")
            if status.get("fresh") and status.get("armed") is not hold and status.get("held") is hold:
                print("LG1 on maintenance hold" if hold else "Ready for TV confirmation")
                return
        raise RunError("Change not confirmed. Check station status.")


def main():
    os.umask(0o077)
    parser = argparse.ArgumentParser(description="Lightning Goats Stream operator tools")
    operations = ("status", "history", "youtube-save", "sync-zap", "signer-check", "public-status", "release", "disarm")
    parser.add_argument("command", choices=operations + ("setup", "stage", "link", "probe", "youtube-set",
                                             "youtube-status", "youtube-clear", "test-window", "enroll", "trial"))
    parser.add_argument("--accept-plaintext-zap-once", action="store_true",
                        help="Accept the unencrypted provider leg for this supervised trial only")
    args = parser.parse_args()
    if args.accept_plaintext_zap_once and args.command != "trial":
        parser.error("Plaintext approval applies only to this trial")
    if args.command in operations:
        permanent(args.command)
    elif args.command == "setup":
        setup()
    elif args.command == "stage":
        for role in ROLES:
            stage(role)
    elif args.command == "link":
        connect()
    elif args.command == "probe":
        probe()
    elif args.command == "test-window":
        from supervise import window
        window()
    elif args.command == "enroll":
        from supervise import enroll
        enroll()
    elif args.command == "trial":
        from supervise import trial
        trial(args.accept_plaintext_zap_once)
    else:
        youtube(args.command)


if __name__ == "__main__":
    try:
        main()
    except KeyboardInterrupt:
        sys.exit("Cancelled")
    except RunError as error:
        sys.exit(str(error))
    except Exception as e:
        sys.exit("Station action failed (" + type(e).__name__ + "). No private diagnostic was printed.")
