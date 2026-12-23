"""A supervised, 20-minute maximum station test. Never change stored firewall settings."""
from contextlib import ExitStack, contextmanager
from datetime import datetime, timezone
import json
from pathlib import Path
import re
import select
import signal
import subprocess
import sys
import time

from .security import PORT, exclusive
from .status import STATUS_PORT, wireguard_route


def command(args, *, query=False):
    proc = subprocess.run(["/usr/bin/sudo", "-n", *args], stdin=subprocess.DEVNULL,
                          stdout=subprocess.PIPE, stderr=subprocess.PIPE, timeout=10, text=True)
    if proc.returncode != 0 and not (query and proc.returncode == 1):
        raise RuntimeError("Private test rule operation rejected")
    if query:
        if args[0].endswith("firewall-cmd") and proc.stdout.strip() != ("yes" if not proc.returncode else "no"):
            raise RuntimeError("Unexpected firewalld response")
        return proc.returncode == 0
    return proc.stdout.strip()


def interface(source, peer):
    rows = json.loads(subprocess.run(["ip", "-j", "route", "get", peer, "from", source],
                                     check=True, timeout=3, capture_output=True).stdout)
    if (len(rows) != 1 or "gateway" in rows[0] or
            not re.fullmatch(r"[A-Za-z0-9_.-]{1,15}", rows[0]["dev"])):
        raise ValueError("The test peer must be directly attached")
    return rows[0]["dev"]


def lg1_rules(net, until):
    wireguard_route(net["local"], net["peer"])
    dev = interface(net["local"], net["peer"])
    fw = "/usr/bin/firewall-cmd"
    zone = command([fw, "--get-zone-of-interface=" + dev])
    if not re.fullmatch("[a-zA-Z0-9_-]{1,45}", zone) or zone == "trusted":
        raise ValueError("Cannot confirm WireGuard zone")
    prefix = [fw, "--zone=" + zone]
    for port in (PORT, STATUS_PORT):
        rule = (f'rule family="ipv4" source address="{net["peer"]}/32" '
                f'destination address="{net["local"]}/32" port port="{port}" protocol="tcp" accept')
        seconds = min(1200, int(until - time.time()))
        if seconds < 10:
            raise RuntimeError("Test window expired")
        yield (prefix + ["--query-rich-rule=" + rule],
               prefix + ["--add-rich-rule=" + rule, "--timeout=" + str(seconds)],
               prefix + ["--remove-rich-rule=" + rule])


def home_rules(net, until):
    dev = interface(net["lan"], net["shield"])
    if subprocess.run(["systemctl", "is-active", "--quiet", "ufw"], timeout=3).returncode:
        raise ValueError("Expected an active HOME firewall")
    # Use the current live user chain. No ufw insert, save, reload or policy change.
    # The UTC match expires independently if the operator terminal disappears.
    prefix = ["/usr/sbin/iptables", "-w", "4"]
    expires = datetime.fromtimestamp(until - 1, timezone.utc).strftime("%Y-%m-%dT%H:%M:%S")
    match = ["ufw-user-input", "-i", dev, "-p", "tcp", "-s", net["shield"] + "/32", "-d", net["lan"] + "/32",
             "--dport", str(PORT), "-m", "time", "--datestop", expires,
             "-m", "comment", "--comment", "lightning-goats-stream-test", "-j", "ACCEPT"]
    yield tuple(prefix + [flag] + match for flag in ("-C", "-A", "-D"))


@contextmanager
def own_rule(spec):
    check, add, remove = spec
    if command(check, query=True):
        raise RuntimeError("A matching rule already exists")
    command(add)
    try:
        if not command(check, query=True):
            raise RuntimeError("Cannot verify temporary test rule")
        yield
    finally:
        if command(check, query=True):
            command(remove)
        if command(check, query=True):
            raise RuntimeError("Rule removal could not be verified")


def supervise(root, net, emit):
    def interrupt(*_):
        raise InterruptedError()
    for event in (signal.SIGTERM, signal.SIGHUP, signal.SIGINT):
        signal.signal(event, interrupt)
    end = int(time.time()) + 1200
    deadline = time.monotonic() + 1190
    with exclusive(root, "access"), ExitStack() as stack:
        entries = (lg1_rules if net["role"] == "lg1" else home_rules)(net, end)
        count = 0
        for rule in entries:
            stack.enter_context(own_rule(rule))
            count += 1
        emit({"ready": True, "rules": count, "expires": end})
        select.select([sys.stdin], [], [], max(0, deadline-time.monotonic()))
    return {"removed": count, "verified": True}
