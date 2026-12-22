"""Explicitly opt-in, runtime-only Fedora rules for one paired Shield and one G1 trial."""
from contextlib import ExitStack, contextmanager
from ipaddress import IPv4Address, ip_network
import json
import subprocess

from device import RunError

SOURCE_PORT, SINK_PORT = 18554, 21935
ZONE = "FedoraWorkstation"
PRIVATE = tuple(map(ip_network, ("10.0.0.0/8", "172.16.0.0/12", "192.168.0.0/16")))


def _call(*args, query=False):
    try:
        proc = subprocess.run(["firewall-cmd", "--zone=" + ZONE, *args],
                              capture_output=True, timeout=20, text=True)
    except (OSError, subprocess.TimeoutExpired):
        raise RunError("Temporary Fedora rule operation unavailable") from None
    if query and proc.returncode == 1 and proc.stdout.strip() == "no":
        return False
    if proc.returncode != 0:
        raise RunError("Fedora did not authorize the requested G1 runtime rule operation")
    if query and proc.stdout.strip() != "yes":
        raise RunError("Unexpected firewalld response")
    return True


def _check_zone(peer, host):
    try:
        link = json.loads(subprocess.check_output(["ip", "-j", "route", "get", peer],
                                                   timeout=5, stderr=subprocess.DEVNULL))[0]
        zone = subprocess.check_output(["firewall-cmd", "--get-zone-of-interface=" + link["dev"]],
                                       timeout=5, stderr=subprocess.DEVNULL, text=True).strip()
    except (OSError, subprocess.SubprocessError, ValueError, IndexError, KeyError):
        raise RunError("Cannot verify the paired Shield's local interface and firewall zone") from None
    if zone != ZONE or link.get("prefsrc") != host or link.get("gateway"):
        raise RunError("Temporary rules require the directly attached FedoraWorkstation LAN")


def rule_text(host, peer, port):
    a, b = IPv4Address(host), IPv4Address(peer)
    if port not in (SOURCE_PORT, SINK_PORT) or a == b or not any(a in net and b in net for net in PRIVATE):
        raise RunError("Refusing a rule outside the G1 private LAN scope")
    return (f'rule family="ipv4" source address="{b}/32" destination address="{a}/32" '
            f'port port="{port}" protocol="tcp" accept')


def _restore(rule, record):
    if _call("--query-rich-rule=" + rule, query=True):
        _call("--remove-rich-rule=" + rule)
    if _call("--query-rich-rule=" + rule, query=True):
        raise RunError("Could not verify removal of a G1 rule. Runtime timeout remains in effect")
    record["removed"] = True


@contextmanager
def temporary(host, peer, ports, seconds, audit):
    """No sudo, reload, permanent rules or changes to entries that predate the run."""
    if not 1 <= seconds <= 3800:
        raise RunError("Refusing an excessive firewall timeout")
    requested = [(port, rule_text(host, peer, port)) for port in ports]
    _check_zone(peer, host)
    with ExitStack() as guards:
        for port, rule in requested:
            existing = _call("--query-rich-rule=" + rule, query=True)
            record = {"port": port, "protocol": "tcp", "shield_only": True, "preexisting": existing}
            audit.append(record)
            if existing:
                continue
            timeout = int(seconds) + 120
            _call("--add-rich-rule=" + rule, "--timeout=" + str(timeout))
            record.update(timeout_s=timeout, removed=False)
            guards.callback(_restore, rule, record)
            if not _call("--query-rich-rule=" + rule, query=True):
                raise RunError("Cannot confirm the temporary G1 rule")
        yield
