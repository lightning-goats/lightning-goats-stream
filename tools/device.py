"""Device-scoped, redacted ADB access for the G1 debug package."""
import ipaddress
import os
import subprocess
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


if __name__ == "__main__":
    import json
    try:
        device = Device()
        print(json.dumps(device.info, indent=2))
    except RunError as error:
        raise SystemExit(str(error))
