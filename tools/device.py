"""Device-scoped, redacted ADB access for the G1 debug package."""
import hashlib
import ipaddress
import json
import os
import re
import socket
import subprocess
import time
from contextlib import contextmanager
from pathlib import Path

PACKAGE = "org.lightninggoats.shield.poc"
ACTIVITY = PACKAGE + "/org.lightninggoats.shield.MainActivity"
ROOT = Path(__file__).resolve().parents[1]
APK = ROOT / "app/build/outputs/apk/debug/app-debug.apk"


class RunError(Exception):
    """Only constant messages and validated public fields may reach a report."""


def _adb(*args, data=None, timeout=15):
    try:
        result = subprocess.run(["adb", *args], input=data, capture_output=True, timeout=timeout)
    except (OSError, subprocess.TimeoutExpired):
        raise RunError("ADB unavailable or timed out") from None
    if result.returncode:
        raise RunError("ADB command failed")
    return result.stdout


class Device:
    def __init__(self):
        listing = _adb("devices", "-l").decode().splitlines()
        authorized = {}
        for line in listing:
            parts = line.split()
            if len(parts) >= 2 and parts[1] == "device":
                authorized[parts[0]] = parts[2:]
        serial = os.getenv("ANDROID_SERIAL")
        if not serial:
            shields = [s for s, props in authorized.items() if any(
                p.lower().startswith("model:shield") or p in ("device:mdarcy", "device:darcy", "device:foster")
                for p in props)]
            if len(shields) != 1:
                raise RunError("Select a single authorized Shield with ANDROID_SERIAL")
            serial = shields[0]
        if serial not in authorized:
            raise RunError("Selected device is not authorized or connected")
        self.serial = serial
        self.info = {}
        for name in ("ro.product.manufacturer", "ro.product.model", "ro.product.device",
                     "ro.build.version.sdk", "ro.product.cpu.abilist", "ro.build.version.release",
                     "ro.build.version.incremental", "ro.build.version.security_patch",
                     "ro.build.version.nvidia", "ro.nvidia.software.version"):
            value = self.shell("getprop", name)
            if value:
                self.info[name] = value
        if (self.info.get("ro.product.manufacturer", "").lower() != "nvidia"
                or "shield" not in self.info.get("ro.product.model", "").lower()
                or self.info.get("ro.product.device", "").lower() == "sif"):
            raise RunError("Selected hardware conflicts with Shield Pro. Check ANDROID_SERIAL")

    def adb(self, *args, **kwargs):
        return _adb("-s", self.serial, *args, **kwargs)

    def shell(self, *args, **kwargs):
        return self.adb("shell", *args, **kwargs).decode(errors="replace").strip()

    def lan_ip(self):
        try:
            ip = ipaddress.IPv4Address(self.serial.split(":")[0])
        except ValueError:
            raise RunError("LAN testing needs an IPv4 network ADB connection") from None
        if not any(ip in ipaddress.ip_network(net) for net in ("10.0.0.0/8", "172.16.0.0/12", "192.168.0.0/16")):
            raise RunError("LAN tests require a private IPv4 Shield")
        return str(ip)

    def existing_state(self):
        """Inspect without relaunching. Android may cache a process after Exit."""
        pid = self.shell("pidof " + PACKAGE + " || true")
        if not pid:
            return None
        if not pid.isdecimal():
            raise RunError("Ambiguous Shield process")
        try:
            with self.commands(attempts=2) as ctrl:
                return ctrl.call("status")
        except RunError:
            # A closed activity has no ADB listener. Fail closed on an
            # ambiguous process, a running worker or an owned connection.
            rows = self.shell("ps -T -p " + pid + " -o PID,TID,COMM").splitlines()
            threads = [row.split(maxsplit=2) for row in rows if row.split() and row.split()[0] == pid]
            if (not threads or not any(row[1:2] == [pid] for row in threads) or
                    any(len(row) != 3 or row[2].startswith(("G1-", "Studio-")) for row in threads) or
                    self.shell("pidof " + PACKAGE + " || true") != pid):
                raise RunError("Cannot confirm that the cached Shield process is inactive") from None
            return None

    def install(self):
        if not APK.is_file():
            raise RunError("Missing debug APK")
        # A debug update resets the process. Do not interrupt an owned run,
        # a live confirmation or an on-air session, even on another APK.
        state = self.existing_state()
        if state and (state.get("broadcasting") or state.get("pairing") or state.get("paused")
                      or state.get("streaming") or state.get("running") and
                      (state.get("managed") or state.get("encoderEnabled") or state.get("selectedEncoder")
                       or state.get("connections"))):
            raise RunError("An active session prevents updating the Shield")
        output = self.adb("install", "-r", "-t", str(APK), timeout=100)
        if b"Success" not in output:
            raise RunError("Shield rejected the G1 APK")
        return self.verified_apk()

    def verified_apk(self):
        # Query only this debug package. Android randomizes the private
        # installation path. Neither it nor the ADB serial belongs in evidence.
        path = self.shell("pm", "path", PACKAGE)
        if not re.fullmatch(r"package:/data/app/(?:[A-Za-z0-9_~+=-]+/)?"
                            + re.escape(PACKAGE) + r"-[A-Za-z0-9_~+=-]+/base\.apk", path):
            raise RunError("Cannot identify the standalone G1 package")
        parts = self.shell("sha256sum", path[8:]).split()
        if not parts or parts[0] != hashlib.sha256(APK.read_bytes()).hexdigest():
            raise RunError("Installed G1 package differs from the tested APK")
        return parts[0]

    def media_components(self, names):
        pid = self.shell("pidof", PACKAGE)
        if not pid.isdecimal():
            return []
        output = self.shell("dumpsys media.resource_manager | grep -A 18 -w " + pid + " || true")
        section = []
        for line in output.splitlines():
            if re.search(r"\bpid\b", line, re.I) and not re.search(r"\b" + pid + r"\b", line):
                break
            section.append(line)
        return sorted(name for name in names if name and any(name in line for line in section))

    def health_start(self):
        # Keep process identity and the device clock local to this collector.
        pid = self.shell("pidof", PACKAGE)
        epoch = self.shell("date", "+%s")
        if not pid.isdecimal() or not epoch.isdecimal():
            raise RunError("Cannot sample the G1 process")
        return pid, int(epoch)

    def health_end(self, initial):
        pid, since = initial
        current = self.shell("pidof", PACKAGE)
        result = {"same_process": current == pid, "anrs": None, "crashes": None}
        # Only matching event names and times leave Android. Do not retrieve
        # unrelated logs, crash text, arguments, stack traces or credentials.
        try:
            rows = self.shell("logcat -b events -d -v epoch -s am_anr:I am_crash:I | "
                              "grep -F '" + PACKAGE + "' | cut -c 1-160 | "
                              "sed -nE 's/^ *([0-9]+)\\.[0-9]+.* (am_anr|am_crash) *:.*/\\1 \\2/p'",
                              timeout=10)
            if "error" in rows.lower() or "denied" in rows.lower() or "not found" in rows.lower():
                return result
            events = [line.split()[1] for line in rows.splitlines()
                      if re.fullmatch(r"[0-9]+ (am_anr|am_crash)", line) and int(line.split()[0]) >= since]
            result.update(anrs=events.count("am_anr"), crashes=events.count("am_crash"))
        except RunError:
            pass
        return result

    @contextmanager
    def control(self):
        power = self.shell("dumpsys power | grep 'mWakefulness='")
        if "Dreaming" in power or "Asleep" in power or "Dozing" in power:
            self.shell("input", "keyevent", "KEYCODE_WAKEUP")
            time.sleep(.8)
        # Use the same task identity for dashboard and Android TV launches.
        result = self.shell("am", "start", "-W", "-a", "android.intent.action.MAIN", "-c",
                            "android.intent.category.LEANBACK_LAUNCHER", "-f", "0x10200000",
                            "-n", ACTIVITY, timeout=25)
        if "Error" in result or "Exception" in result:
            raise RunError("G1 activity did not start")
        with self.commands() as connection:
            yield connection

    @contextmanager
    def commands(self, attempts=28):
        """Inspect the debug package without launching or navigating any activity."""
        target = "localabstract:org.lightninggoats.shield.poc.g1"
        port = int(self.adb("forward", "--no-rebind", "tcp:0", target))
        try:
            for _ in range(attempts):
                conn = None
                try:
                    conn = socket.create_connection(("127.0.0.1", port), timeout=10)
                    connection = Commands(conn)
                    connection.call("status")
                    break
                except (OSError, ValueError, RunError):
                    if conn:
                        conn.close()
                    time.sleep(.35)
            else:
                raise RunError("G1 control unavailable. Check the TV and app startup")
            try:
                yield connection
            finally:
                connection.close()
        finally:
            rows = self.adb("forward", "--list").decode().splitlines()
            if any(row.split() == [self.serial, f"tcp:{port}", target] for row in rows):
                self.adb("forward", "--remove", f"tcp:{port}")

    @contextmanager
    def reverse(self, remote, local):
        endpoint = f"tcp:{remote}"
        self.adb("reverse", "--no-rebind", endpoint, f"tcp:{local}")
        try:
            yield
        finally:
            mappings = self.adb("reverse", "--list").decode().splitlines()
            if any(line.split()[-2:] == [endpoint, f"tcp:{local}"] for line in mappings):
                self.adb("reverse", "--remove", endpoint)


class Commands:
    def __init__(self, conn):
        self.conn = conn
        self.file = conn.makefile("rb")

    def call(self, command, **kwargs):
        self.conn.sendall(json.dumps(dict(cmd=command, **kwargs)).encode() + b"\n")
        result = self.file.readline(512 * 1024)
        if not result:
            raise RunError("Lost the app control channel")
        data = json.loads(result)
        if not data.get("ok"):
            raise RunError("The Shield rejected the G1 command")
        return data

    def close(self):
        self.file.close()
        self.conn.close()


if __name__ == "__main__":
    try:
        device = Device()
        print(json.dumps(device.info, indent=2))
    except RunError as error:
        raise SystemExit(str(error))
