"""Run the pinned upstream browser tests on the reference or captured HTML files.

Each browser request and WebSocket is handled by the upstream in-memory fixture.
The camera, overlay service, payments and relays are never addressed.
"""
from argparse import ArgumentParser
from datetime import datetime, timezone
import hashlib
import importlib.util
import io
import json
import os
from pathlib import Path
import shutil
import tarfile
import tempfile
import unittest

ROOT = Path(__file__).resolve().parents[1]
REF = "b2e2768f8350a8f5e627f6322cdd898b9e354d39"
ARCHIVE = "f150b51d2ffde484b9391db9984e380037563e5def67026e0712686658b8654f"
ASSETS = ("web/overlay.css", "web/overlay.html", "web/overlay.js", "web/vendor/qrcode.js")


def digest(data):
    return hashlib.sha256(data).hexdigest()


def extract(place, captured):
    source = ROOT / ".private/ref/overlay.tar.gz"
    if digest(source.read_bytes()) != ARCHIVE:
        raise ValueError("Expected the pinned overlay source archive")
    changed = []
    with tarfile.open(source, "r:gz") as archive:
        for member in archive:
            name = member.name.removeprefix("lightning-goats-" + REF + "/")
            if not member.isfile() or (name not in (*ASSETS, "tests/website/test_overlay.py",
                                                    "tests/website/fixtures/cashu-requests.json")
                                       and not name.startswith("web/images/")):
                continue
            target = place / name
            if not target.resolve().is_relative_to(place) or member.size > 8_000_000:
                raise ValueError("Unexpected reference asset")
            target.parent.mkdir(exist_ok=True, parents=True)
            data = archive.extractfile(member).read()
            if captured and name in ASSETS:
                local = (ROOT / ".private/overlay-assets" / target.name).read_bytes()
                if local != data:
                    changed.append(target.name)
                data = local
            target.write_bytes(data)
    return changed


def main():
    os.umask(0o077)
    parser = ArgumentParser()
    parser.add_argument("--captured", action="store_true", help="Use the local overlay snapshot with the reference artwork")
    options = parser.parse_args()
    os.environ["LG_CHROMIUM"] = os.environ.get("LG_CHROMIUM") or shutil.which("chromium-browser") or "chromium"
    os.environ.pop("LG_CASHU_REQUEST_FIXTURES", None)
    with tempfile.TemporaryDirectory(dir=ROOT / ".private") as tmp:
        base = Path(tmp).resolve()
        changed = extract(base, options.captured)
        spec = importlib.util.spec_from_file_location("upstream_overlay", base / "tests/website/test_overlay.py")
        module = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(module)
        tests = unittest.defaultTestLoader.loadTestsFromTestCase(module.OverlayBrowserTests)
        result = unittest.TextTestRunner(stream=io.StringIO()).run(tests)
        report = {"tests": result.testsRun, "upstream": REF, "captured_page": options.captured,
                  "differing_files": changed, "offline": True, "passed": result.wasSuccessful(),
                  "failures": [case.id() for case, _ in result.failures], "errors": [case.id() for case, _ in result.errors],
                  "skipped": len(result.skipped)}
        print(json.dumps(report))
        path = ROOT / "evidence"
        path.mkdir(mode=0o700, exist_ok=True)
        suffix = "-overlay-captured.json" if options.captured else "-overlay-reference.json"
        (path / datetime.now(timezone.utc).strftime("%Y%m%dT%H%M%SZ" + suffix)).write_text(json.dumps(report, indent=2)+"\n")
        return int(not result.wasSuccessful())


if __name__ == "__main__":
    raise SystemExit(main())
