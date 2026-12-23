"""Run only fixed HOME jobs inside bounded, unprivileged transient units."""
from concurrent.futures import ThreadPoolExecutor
import hashlib
import json
import os
from pathlib import Path
import pwd
import re
import secrets
import subprocess
from types import SimpleNamespace

from .security import load_json, private_dir, store_private
from .watcher import load_zap

# These are maxima, including signer and subprocess deadlines. No remote action
# accepts an executable, a filename, a message, a duration or a unit name.
LIMITS = {"check": 50, "account": 60, "deliver": 75, "watch": 620}
CREDENTIALS = Path("/etc/credstore.encrypted")
JOB = "announcer-job.json"


def credential_name(basename):
    if (not isinstance(basename, str) or not re.fullmatch(r"[A-Za-z0-9][A-Za-z0-9_.-]{0,95}", basename)
            or ".." in basename):
        raise ValueError("Expected the approved encrypted credential's basename")
    return basename


def provision(root, basename):
    """Host-local provisioning. Save a reference only, refuse implicit changes."""
    name = credential_name(basename)
    settings = {"version": 1, "client": name}
    target = private_dir(root) / JOB
    if target.exists() and load_json(target) != settings:
        raise ValueError("Review the existing HOME credential selection")
    store_private(target, settings)


def public_status(root, bundle):
    """Read both public resources. Do not load a signer credential."""
    profile = load_json(root / "announcer.json")
    directory = private_dir(root / "announcer")
    tool = directory / ".local/bin/nak"
    if hashlib.sha256(tool.read_bytes()).hexdigest() != profile["nak"]:
        raise ValueError("Unexpected nak")
    signer = SimpleNamespace(nak=tool, public_key=profile["public"])
    zap = load_zap(bundle)
    # This is a short-lived SSH task. Neither child sees the SSH environment.
    os.environ.clear()
    os.environ.update(HOME=str(directory), PATH="/usr/local/bin:/usr/bin:/bin", LANG="C.UTF-8")
    def youtube():
        from .announcement import youtube_lookup
        state, _ = youtube_lookup(zap, directory)
        if state not in ("OFFLINE", "not_live", "post_live", "was_live", "is_live", "is_upcoming"):
            raise ValueError("Indeterminate YouTube status")
        return state
    def provider():
        found = zap.find_live_event(zap.read_events(signer), signer.public_key, zap.API_URL)
        return "is_live" if found else "no_live_event"
    result = {}
    with ThreadPoolExecutor(max_workers=2) as pool:
        pending = {"youtube": pool.submit(youtube), "zap": pool.submit(provider)}
        for key, future in pending.items():
            try:
                result[key] = future.result()
            except Exception:
                result[key] = "unknown"
    state = directory / ".local/state/nostr-stream-zap/state.json"
    result["pending"] = state.exists() and bool(load_json(state))
    return result


def arguments(root, bundle, action):
    if action not in LIMITS or os.getuid() == 0:
        raise ValueError("Approved non-root HOME operation required")
    label = "lightning-goats-stream-test-" + secrets.token_hex(6)
    config = load_json(root / JOB)
    if set(config) != {"version", "client"} or type(config["version"]) is not int or config["version"] != 1:
        raise ValueError("Review HOME job settings")
    client = CREDENTIALS / credential_name(config["client"])
    allowed = Path.home() / ".lightning-goats-shield"
    if (root != allowed / "private-home" or bundle.parent != allowed / "staging" or
            not re.fullmatch("home-[0-9a-f]{16}", bundle.name) or
            not re.fullmatch(r"/[a-zA-Z0-9_./-]+", str(allowed))):
        raise ValueError("Unexpected HOME paths")
    private_dir(root)
    private_dir(bundle)
    props = [f"RuntimeMaxSec={LIMITS[action]}s", "NoNewPrivileges=yes", "UMask=0077", "PrivateTmp=yes",
             "PrivateDevices=yes", "ProtectSystem=strict", "ProtectHome=read-only", "ReadWritePaths=" + str(root),
             "ProtectKernelTunables=yes", "ProtectKernelLogs=yes", "ProtectControlGroups=yes", "LimitCORE=0",
             "RestrictSUIDSGID=yes", "RestrictRealtime=yes", "RestrictAddressFamilies=AF_UNIX AF_INET AF_INET6 AF_NETLINK",
             "LoadCredentialEncrypted=nostr-client-key:" + str(client)]
    name = pwd.getpwuid(os.getuid()).pw_name
    digest = hashlib.sha256((bundle / "manifest.json").read_bytes()).hexdigest()
    return ["/usr/bin/sudo", "-n", "/usr/bin/systemd-run", "--quiet", "--pipe", "--collect", "--wait",
            "--unit=" + label, "--uid=" + name, "--service-type=exec", *["--property=" + v for v in props],
            "--", "/usr/bin/python3", "-I", "-B", "-c", CHILD, str(root), str(bundle), action, digest]


CHILD = """
import sys,os,hashlib,json
from pathlib import Path
os.umask(0o077)
try:
    root, bundle = Path(sys.argv[1]), Path(sys.argv[2])
    if os.getuid()==0 or hashlib.sha256((bundle/'manifest.json').read_bytes()).hexdigest()!=sys.argv[4]:
        raise ValueError()
    sys.path.insert(0,str(bundle))
    from studio import integrity
    if integrity()!='home':
        raise ValueError()
    from relay.announcement import run
    run(root,bundle,sys.argv[3])
except Exception as error:
    print(json.dumps({'step':'blocked','category':type(error).__name__}),flush=True)
    sys.exit(2)
"""


def valid_event(data):
    if not isinstance(data, dict) or data.get("step") not in (
            "preparing", "client_verified", "account_verified", "delivery_confirmed", "monitor_ready",
            "monitor", "monitor_finished", "monitor_expired", "blocked"):
        return False
    for key, value in data.items():
        if key == "step":
            continue
        if key == "signal" and value in ("live", "idle", "unknown"):
            continue
        if key == "category" and value in ("ValueError", "RuntimeError", "PermissionError", "OSError", "ZapError",
                                           "FileNotFoundError", "TimeoutError", "TimeoutExpired", "SSLError",
                                           "ConnectionRefusedError", "CalledProcessError", "BlockingIOError"):
            continue
        if key == "attempts" and type(value) is int and 0 <= value <= 3:
            continue
        if key == "has_credit" and value is None:
            continue
        if type(value) is bool and key in ("basic", "zap_tls", "plaintext", "provider", "compatible_port",
                                           "simple_key", "secure_option", "has_credit", "youtube", "goal",
                                           "notes", "synced", "retired"):
            continue
        return False
    return True


def execute(root, bundle, action, emit):
    command = arguments(root, bundle, action)
    with subprocess.Popen(command, stdin=subprocess.DEVNULL, stdout=subprocess.PIPE,
                          stderr=subprocess.DEVNULL) as proc:
        for line in iter(lambda: proc.stdout.readline(2048), b""):
            if not line.endswith(b"\n"):
                raise ValueError("Invalid response")
            data = json.loads(line)
            if not valid_event(data):
                raise ValueError("Unexpected job response")
            emit(data)
        if proc.wait(timeout=8):
            raise RuntimeError("HOME job failed")
    return {"completed": True}
