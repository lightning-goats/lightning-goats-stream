"""Command line for the private Shield G1 experiment."""
import argparse
import hashlib
import importlib.util
import json
import os
from pathlib import Path
import shutil
import signal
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
    report["build_tools_34"] = (sdk / "build-tools/34.0.0/aapt2").is_file()
    report["ndk_r27c"] = (sdk / "ndk/27.2.12479018/ndk-build").is_file()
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
    sub.add_parser("configure-overlay", help="Provision the private HTML page on this laptop")
    page = sub.add_parser("camera-overlay", help="1080p camera and real HTML page, no test graphics")
    page.add_argument("--seconds", type=int, default=120)
    page.add_argument("--verify", action="store_true", help="Verify a bounded private encode over ADB")
    sub.add_parser("check-transport")
    sub.add_parser("pair-relay", help="Enroll this Shield with an initialized private relay. No broadcast")
    tv = sub.add_parser("check-tv", help="Exercise TV app launch, pause, resume and exit on two private receivers")
    tv.add_argument("--profile", choices=("fixture", "instar-private"), required=True)
    tv.add_argument("--resume-saved", action="store_true", help="Restore the saved private camera and prior TV mute")
    dual = sub.add_parser("check-relay", help="Two private RTMPS mock receivers via ADB on this laptop")
    dual.add_argument("--profile", choices=("fixture", "instar-private"), required=True)
    dual.add_argument("--seconds", type=int, default=45)
    dual.add_argument("--no-fault", action="store_true", help="Omit the isolated mock zap.stream interruption")
    dual.add_argument("--resume-saved", action="store_true", help="Restore the saved private camera with TV audio")
    sub.add_parser("check-scroll", help="Measure scrolling text in the installed APK's private encoded video")
    sub.add_parser("check-mux", help="Short Shield AVC-only synthetic MediaMuxer diagnostic")
    sub.add_parser("check-controls", help="Test D-pad Start, detach, reattach and Stop in the focused debug app")
    sub.add_parser("preview", help="Prepare the loopback source for manual Start preview")
    access = sub.add_parser("lan-access", help="Operator-local authentication for two expiring Fedora rules")
    access.add_argument("--close", action="store_true", help="Close only the matching rules added by this lease")
    pair = sub.add_parser("qualify-lan", help="Run both G1 suites on one APK and summarize A through E")
    pair.add_argument("--temporary-firewall", action="store_true",
                      help="Use local sudo for the two approved expiring rules and remove them on exit")
    sub.add_parser("canary")
    observe = sub.add_parser("observe", help="Record a physical TV observation during a visible trial")
    observe.add_argument("--trial", required=True, choices=("A", "C", "D"))
    observe.add_argument("--state", required=True, choices=("smooth", "stuttering", "absent"))
    observe.add_argument("--strip", default="unknown", choices=("yes", "no", "unknown"))
    run = sub.add_parser("run")
    run.add_argument("--profile", choices=("fixture", "instar-private"), required=True)
    run.add_argument("--suite", choices=("smoke", "baseline", "encode-only", "faults", "camera-smoke", "qualification"), required=True)
    run.add_argument("--transport", choices=("lan", "reverse"), default="lan")
    run.add_argument("--temporary-firewall", action="store_true",
                     help="Authorize temporary Shield-only firewalld rules for the duration of each LAN trial")
    run.add_argument("--installed", action="store_true", help="Reinstall the most recent local debug APK")
    report = sub.add_parser("report")
    report.add_argument("--latest", action="store_true", required=True)
    args = parser.parse_args()
    if args.command == "configure":
        configure()
    elif args.command == "configure-overlay":
        from overlay_preview import configure_page
        configure_page()
    elif args.command == "camera-overlay":
        from overlay_preview import preview
        return preview(args.seconds, args.verify)
    elif args.command == "lan-access":
        from lan_access import manage
        manage(args.close)
    elif args.command == "observe":
        from observations import record
        print(json.dumps(record(args.trial, args.state, args.strip)))
    elif args.command == "doctor":
        return doctor()
    elif args.command == "qualify-lan":
        from run_g1 import run
        return run(args)
    elif args.command == "run":
        if args.temporary_firewall and args.transport != "lan":
            parser.error("--temporary-firewall is limited to the direct LAN transport")
        if (args.profile == "fixture") != (args.suite in ("smoke", "baseline", "encode-only", "faults")):
            parser.error("The selected suite does not match the profile")
        from run_g1 import run
        return run(args)
    elif args.command == "report":
        from campaign import latest
        print(latest())
    elif args.command == "check-transport":
        from check_transport import check
        print(json.dumps(check(), indent=2))
    elif args.command == "pair-relay":
        from shield_relay import pair
        return pair()
    elif args.command == "check-tv":
        from check_tv import run
        return run(args.profile, restore=args.resume_saved)
    elif args.command == "check-relay":
        from shield_relay import check
        return check(args.profile, args.seconds, fault=not args.no_fault, restore=args.resume_saved)
    elif args.command == "check-scroll":
        from check_scroll import check
        return check()
    elif args.command == "check-mux":
        from check_mux import diagnose
        print(json.dumps(diagnose(), indent=2))
    elif args.command in ("preview", "check-controls"):
        from controls import remote
        print(json.dumps(remote(automatic=args.command == "check-controls"), indent=2))
    elif args.command == "canary":
        from run_g1 import challenge, exclusive
        (ROOT / ".private").mkdir(exist_ok=True, mode=0o700)
        with exclusive():
            device = Device()
            device.install()
            print(json.dumps(challenge(device, None), indent=2))


if __name__ == "__main__":
    # A terminated foreground collector must still unwind its device and
    # receiver contexts, just like an operator stopping it with Ctrl+C.
    signal.signal(signal.SIGTERM, signal.default_int_handler)
    try:
        sys.exit(main())
    except KeyboardInterrupt:
        sys.exit(130)
    except RunError as exc:
        sys.exit(str(exc))
