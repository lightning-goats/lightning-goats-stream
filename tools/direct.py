"""Fedora operator utility for the optional, separate LG1 media peer."""
import argparse
import json
import os
from pathlib import Path
import subprocess
import time

from device import Device, RunError
from relay.security import store_private
from station import PRIVATE, ssh, state

PEER = Path(__file__).with_name("direct_peer.py")
VERIFY = """
import time
h = json.loads((ROOT / "health.json").read_text())
net = json.loads((ROOT / "network.json").read_text())
client = json.loads((ROOT / "direct.json").read_text())["client"]
public = next(row.split()[0] for row in run(WG, "show", "wg0", "allowed-ips").splitlines()
              if row.split()[1:] == [client+"/32"])
zone = run(FW, "--get-zone-of-interface=wg0")
drops, rule, expected = config(client, net["local"], public, zone)
ensure(UNIT.read_text() == expected and run(SYSTEM, "is-active", SERVICE) == "active")
ensure(run(SYSTEM, "is-enabled", SERVICE) == "enabled")
for prefix in ([FW], [FW,"--permanent"]):
    ensure(run(*prefix, "--zone="+zone, "--query-rich-rule="+rule, query=True))
    for drop in drops:
        ensure(run(*prefix, "--direct", "--query-rule", *drop.split(), query=True))
handshake = next(int(row.split()[1]) for row in run(WG,"show","wg0","latest-handshakes").splitlines()
                 if row.split()[0] == public)
def media_client():
    connections = run("ss", "-Hnt", "state", "established", "sport", "=", ":31935")
    return any(row.split()[-1].rpartition(":")[0] == client for row in connections.splitlines())
h = json.loads((ROOT / "health.json").read_text())
ensure(0 <= time.time()-h["observed_at"] < 10)
print(json.dumps(dict(peer_active=True, restricted=True, handshake=bool(handshake),
                      direct_allowed=h.get("direct_available") is True, direct_checks=int(h.get("direct_checks",0)),
                      publisher=h["publisher"], direct_socket=media_client(),
                      sending={k:bool(v["recent_send"] and v["publish_hint"]) for k,v in h.get("outputs",{}).items()})))
"""


def execute(action, endpoint, payload=None):
    script = PEER.read_text()
    if action == "status":
        script = script.split('if __name__ == "__main__":')[0] + VERIFY
    data = json.dumps(payload).encode() if payload else b""
    result = subprocess.run(ssh("lg1", ["python3", "-IB", "-c", script, action, endpoint]),
                            input=data, capture_output=True, timeout=90)
    if result.returncode:
        raise RunError("LG1 could not verify the requested direct peer operation")
    return json.loads(result.stdout)


def compare():
    """Measure private upload delivery without changing the saved path."""
    edge, home = state()
    if (not edge["fresh"] or edge["pending"] or edge["held"] or not edge["armed"] or edge["publisher"]
            or not home["fresh"] or home["live"] or not home["authoritative"]):
        raise RunError("Upload comparison requires an off-air station")
    device = Device()
    device.verified_apk()
    with device.commands() as control:
        for direct in (True, False):
            s = control.call("status")
            if (s["pairing"] or s["streaming"] or s["paused"] or s["broadcasting"] or
                    not s["directSelected"] or not s["foreground"]):
                raise RunError("Use Direct LG1 in standby or camera preview")
            control.call("uploadCheck", direct=direct, kbps=3200, paced=True)
            for _ in range(42):
                time.sleep(1)
                result = control.call("status")
                if not result["pairing"]:
                    break
            name = "Direct" if direct else "HOME"
            if result["pairResult"] != "measured":
                print(name, "incomplete")
                if result["pairing"]:
                    raise RunError("Upload check timed out")
            else:
                blocks, lag, *arrivals = map(int, result["uploadMs"].split(","))
                if blocks != 384 or len(arrivals) != 12:
                    raise RunError("Incomplete receipt")
                print(name, "4.8 MB received in", arrivals[-1], "ms, peak sender delay", lag, "ms")
            time.sleep(1)


def provision(endpoint):
    edge, home = state()
    if (not edge["fresh"] or edge["pending"] or edge["held"] or not edge["armed"] or edge["publisher"]
            or not home["fresh"] or home["live"] or not home["authoritative"]):
        raise RunError("Direct setup requires an idle station")
    profile = execute("check", endpoint)
    device = Device()
    device.verified_apk()
    with device.commands() as control:
        snapshot = control.call("status")
        if (snapshot["running"] or snapshot["pairing"] or not snapshot["relaySaved"]
                or snapshot["directSelected"] or not snapshot["foreground"]):
            raise RunError("Open the paired, idle TV app before setup")
        response = control.call("directSetup", profile=profile)
    pair = dict(profile=profile, publicKey=response["publicKey"])
    folder = PRIVATE/"direct"
    folder.mkdir(mode=0o700, exist_ok=True)
    store_private(folder/"pair.json", pair)
    if execute("install", endpoint, pair) != {"installed": True}:
        raise RunError("Unexpected peer installation result")
    print("Peer installed. Load the direct-capable LG1 relay off air before using TV Settings.")


if __name__ == "__main__":
    os.umask(0o077)
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("action", choices=("status", "check", "install", "compare"), default="status", nargs="?")
    parser.add_argument("--endpoint", help="LG1 public hostname for first-time setup")
    args = parser.parse_args()
    if args.action in ("check", "install") and not args.endpoint:
        parser.error("Specify --endpoint for initial setup")
    if args.action == "compare":
        compare()
    elif args.action == "install":
        provision(args.endpoint)
    elif args.action == "status":
        print(execute("status", "-"))
    else:
        execute("check", args.endpoint)
        print("Peer prerequisites verified, no changes")
