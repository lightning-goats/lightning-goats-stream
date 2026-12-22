"""Command line for the private Shield G1 experiment."""
import argparse
from datetime import datetime, timezone
import hashlib
import importlib.util
import json
import os
from pathlib import Path
import shutil
import subprocess
import sys

from device import APK, Device, ROOT, RunError
from profile_g1 import CONFIG, configure


def doctor():
    report = {}
    for command in ("ffmpeg", "ffprobe", "adb"):
        report[command] = bool(shutil.which(command))
    if report["ffmpeg"]:
        codecs = subprocess.check_output(["ffmpeg", "-hide_banner", "-encoders"], stderr=subprocess.DEVNULL)
        report["libx264"] = b" libx264 " in codecs
        report["aac"] = b" aac " in codecs
    for module in ("av", "numpy", "PIL", "qrcode", "zxingcpp"):
        report[module] = bool(importlib.util.find_spec(module))
    jar = ROOT / "gradle/wrapper/gradle-wrapper.jar"
    report["gradle_8_9"] = jar.is_file() and hashlib.sha256(jar.read_bytes()).hexdigest() == \
        "498495120a03b9a6ab5d155f5de3c8f0d986a449153702fb80fc80e134484f17"
    sdk = Path(os.environ.get("ANDROID_HOME") or os.environ.get("ANDROID_SDK_ROOT") or ROOT / ".private/sdk")
    report["sdk_35"] = (sdk / "platforms/android-35/android.jar").exists()
    report["local_jdk17"] = (ROOT / ".private/tools/jdk-17.0.21.1+2/bin/javac").exists()
    report["camera_profile_present"] = CONFIG.is_file()
    report["debug_apk"] = APK.is_file()
    try:
        device = Device()
        report["shield"] = device.info
        report["network_adb"] = bool(device.lan_ip())
    except RunError as problem:
        report["device_error"] = str(problem)
    print(json.dumps(report, indent=2))
    return int("device_error" in report or not all(report[x] for x in
               ("gradle_8_9", "ffmpeg", "ffprobe", "libx264", "aac", "av", "numpy", "PIL", "zxingcpp", "qrcode")))


def main():
    parser = argparse.ArgumentParser(description="Private G1 tests for NVIDIA SHIELD TV Pro")
    sub = parser.add_subparsers(dest="command", required=True)
    sub.add_parser("doctor")
    sub.add_parser("configure")
    sub.add_parser("check-transport")
    args = parser.parse_args()
    if args.command == "configure":
        configure()
    elif args.command == "doctor":
        return doctor()
    elif args.command == "check-transport":
        from check_transport import check
        print(json.dumps(check(), indent=2))


if __name__ == "__main__":
    try:
        sys.exit(main())
    except RunError as exc:
        sys.exit(str(exc))
