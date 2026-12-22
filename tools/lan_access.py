"""One operator-local sudo prompt for the two narrow, expiring G1 rules.

Only the stock firewalld CLI is privileged. Run the harness and ADB as the
normal operator. Do not store or request a password in this program.
"""
from datetime import datetime, timezone
import hashlib
import json
import os
import subprocess
import sys
import time

from device import Device, ROOT, RunError
from lan_rules import _call, _check_zone, rule_text, SOURCE_PORT, SINK_PORT, ZONE
from run_g1 import route, save

LEASE = ROOT / ".private/lan-access.json"
TIMEOUT = 10800


def change(operation, rule):
    if operation not in ("add", "remove"):
        raise RunError("Unexpected firewall operation")
    args = ["/usr/bin/sudo", "--", "/usr/bin/firewall-cmd", "--zone=" + ZONE,
            "--" + operation + "-rich-rule=" + rule]
    if operation == "add":
        args.append("--timeout=" + str(TIMEOUT))
    # sudo reads the local terminal directly. No password passes through the harness.
    if subprocess.run(args).returncode:
        raise RunError("Local authorization or runtime rule change failed")


def manage(close):
    if os.geteuid() == 0 or not sys.stdin.isatty():
        raise RunError("Run from your normal local terminal, without sudo on the harness")
    os.umask(0o077)
    LEASE.parent.mkdir(mode=0o700, exist_ok=True)
    host, peer = route(Device(), "lan")
    _check_zone(peer, host)
    rules = {p: rule_text(host, peer, p) for p in (SOURCE_PORT, SINK_PORT)}
    scope = hashlib.sha256(" ".join(rules.values()).encode()).hexdigest()
    lease = json.loads(LEASE.read_text()) if LEASE.exists() else {}
    if close:
        if lease.get("scope") != scope:
            raise RunError("No matching paired-device G1 lease to close")
        for p in list(lease["added"]):
            rule = rules[p]
            if time.time() < lease["until"] and _call("--query-rich-rule=" + rule, query=True):
                change("remove", rule)
            if _call("--query-rich-rule=" + rule, query=True):
                raise RunError("Rule still present. Review the local lease")
            lease["added"].remove(p)
            save(LEASE, lease)
        print("Verified removal of this G1 lease.")
        return
    if lease.get("added") and time.time() < lease.get("until", 0):
        raise RunError("An active G1 lease already exists")
    lease = {"scope": scope, "added": [], "until": time.time() + TIMEOUT}
    print("Temporary G1 access for only the paired Shield to this laptop on TCP 18554 and 21935.")
    print("Automatic expiry in three hours. Only the system firewall command needs local authentication.")
    try:
        for p, rule in rules.items():
            if _call("--query-rich-rule=" + rule, query=True):
                print(p, "already present, left unchanged")
                continue
            change("add", rule)
            lease["added"].append(p)
            lease["until"] = time.time() + TIMEOUT
            save(LEASE, lease)
            if not _call("--query-rich-rule=" + rule, query=True):
                raise RunError("Could not verify the temporary runtime rule")
            print(p, "verified")
    except (Exception, KeyboardInterrupt):
        for p in list(lease["added"]):
            if _call("--query-rich-rule=" + rules[p], query=True):
                change("remove", rules[p])
            lease["added"].remove(p)
        save(LEASE, lease)
        raise
    # An empty lease records that both entries were already present. A later
    # close must succeed without modifying either operator-owned rule.
    save(LEASE, lease)
    if not lease["added"]:
        print("Both entries existed already. No rules changed.")
        return
    print("Automatic expiry by", datetime.fromtimestamp(lease["until"], timezone.utc).isoformat())
    print("To end early after testing, run ./tools/shield-poc lan-access --close")
