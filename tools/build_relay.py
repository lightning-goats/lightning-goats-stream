"""Rebuild the two private RTMP modules in isolation. No activation or remote install."""
import argparse
import hashlib
import os
from pathlib import Path
import subprocess
import tarfile
import tempfile

from prepare_watcher import REVISION, SOURCE, source_file, FILES
from stage_bundle import IDENTIFIER, NGINX, ensure_private

PRIVATE = Path(__file__).resolve().parents[1] / ".private"
REF = PRIVATE / "ref"
BUILD = PRIVATE / "relay-build"
RTMP = "nginx-rtmp-module-" + IDENTIFIER
LEGACY = "1.30.8"
RELEASES = {
    LEGACY: ("pluknet", "D6786CE303D9A9022998DC6CC8464D549AF75C0A",
            "f867314ada32e717b949930859656c48a72dc6657aec598db58af2f98a40e1c1"),
    NGINX: ("arut", "43387825DDB1BB97EC36BA5D007C8D7C15D87369",
            "ac9d2bdee6da1f98e12eedf25775048dab2ca2253a4979f54f0402eaaf414039"),
}
SOURCES = {
    REF / "nostr.tar.gz": ("https://codeload.github.com/lightning-goats/nostr-stream/tar.gz/" + REVISION,
                           "783e842d29902790aa8ce40088d2b46361b881588ef17235046dbbae6410d29c"),
    BUILD / "rtmp-module.tar.gz": ("https://codeload.github.com/arut/nginx-rtmp-module/tar.gz/" + IDENTIFIER,
                                  "20e398b7bbfb5c50a9c11b50dd61fb176941593355e7a820b38d31c71d8c19e6"),
    REF / "yt-dlp/yt-dlp": ("https://github.com/yt-dlp/yt-dlp/releases/download/2026.12.12/yt-dlp",
                            "64dc23fcd1838b1c085d20b4e60c63add7d8847f93348f58f28dc91ddf9a07cf"),
    REF / "yt-dlp/LICENSE": ("https://raw.githubusercontent.com/yt-dlp/yt-dlp/2026.12.12/LICENSE",
                             "7e12e5df4bae12cb21581ba157ced20e1986a0508dd10d0e8a4ab9a4cf94e85c"),
}
MODULE = Path("objs/ngx_rtmp_module.so")


def local_version():
    result = subprocess.run(["nginx", "-v"], check=True, capture_output=True, text=True, timeout=5)
    version = result.stderr.strip().removeprefix("nginx version: nginx/")
    if version not in RELEASES:
        raise ValueError("Local nginx needs a matching verified RTMP module")
    return version


def check_file(path, digest):
    if path.is_symlink() or not path.is_file() or path.stat().st_size > 32 * 1024**2:
        raise ValueError("Missing or invalid source file " + path.name)
    if digest and hashlib.sha256(path.read_bytes()).hexdigest() != digest:
        raise ValueError("Source changed. Review required for " + path.name)


def obtain(path, url, digest, fetch):
    if fetch and not path.exists() and not path.is_symlink():
        with tempfile.TemporaryDirectory(dir=path.parent) as temporary:
            tmp = Path(temporary) / path.name
            subprocess.run(["curl", "-q", "--fail", "--silent", "--show-error", "--location",
                            "--proto", "=https", "--proto-redir", "=https", "--max-time", "90",
                            "--max-filesize", "33554432", "--output", tmp, url], check=True)
            check_file(tmp, digest)
            os.link(tmp, path)
    check_file(path, digest)


def verify_release(version, work, fetch):
    signer, fingerprint, expected = RELEASES[version]
    arc = BUILD / f"nginx-{version}.tar.gz"
    sig = arc.with_suffix(".gz.asc")
    key = BUILD / (signer + ".key")
    obtain(arc, "https://nginx.org/download/" + arc.name, expected, fetch)
    obtain(sig, "https://nginx.org/download/" + sig.name, None, fetch)
    obtain(key, "https://nginx.org/keys/" + key.name, None, fetch)
    ring = work / (signer + ".gpg")
    subprocess.run(["gpg", "--homedir", work, "--no-options", "--batch", "--dearmor",
                    "--output", ring, key], check=True)
    status = subprocess.run(["gpgv", "--homedir", work, "--status-fd", "1", "--keyring", ring, sig, arc],
                            capture_output=True, text=True, check=True).stdout
    signed = [line.split()[2] for line in status.splitlines() if line.startswith("[GNUPG:] VALIDSIG ")]
    if signed != [fingerprint]:
        raise ValueError("Unknown nginx signer")
    print("Verified nginx", version, "archive and signature", flush=True)
    return arc


def extract(archive, work, prefix):
    with tarfile.open(archive) as package:
        count = 0
        for member in package:
            if not member.name.startswith(prefix + "/") and member.name != prefix:
                raise ValueError("Unexpected top-level directory")
            count += member.size
            if count > 160 * 1024**2:
                raise ValueError("Archive exceeds limit")
        package.extractall(work, filter="data")
    return work / prefix


def compile_module(work, archive, version):
    folder = extract(archive, work, "nginx-" + version)
    config = ["./configure", "--prefix=" + str(work / "private-nginx"), "--with-compat", "--with-threads",
              "--with-file-aio", "--with-http_ssl_module"]
    if version == NGINX:
        config.append("--with-debug")
    config.append("--add-dynamic-module=" + str(work / RTMP))
    subprocess.run(config, cwd=folder, check=True, stdout=subprocess.DEVNULL, timeout=160)
    subprocess.run(["make", "-j2", "modules"], cwd=folder, check=True, stdout=subprocess.DEVNULL, timeout=200)
    check_file(folder / MODULE, None)
    print("Compiled", version, "private RTMP module", flush=True)
    return folder


def build(fetch, check):
    os.umask(0o077)
    for directory in (PRIVATE, REF, REF / "yt-dlp", BUILD):
        ensure_private(directory)
    for path, (url, checksum) in SOURCES.items():
        obtain(path, url, checksum, fetch)
    with tempfile.TemporaryDirectory(dir=BUILD, prefix="verify-") as temp:
        work = Path(temp)
        archives = {version: verify_release(version, work, fetch) for version in RELEASES}
        if not SOURCE.exists():
            source = extract(REF / "nostr.tar.gz", work, SOURCE.name)
            source.rename(SOURCE)
        for name in FILES:
            source_file(name)
        mod = extract(BUILD / "rtmp-module.tar.gz", work, RTMP)
        subprocess.run(["patch", "--batch", "--fuzz=0", "-p1"], cwd=mod,
                       input=source_file("nginx/rtmp-publish-metadata.patch"), check=True)
        for version, archive in archives.items():
            expected = BUILD / ("nginx-" + version)
            if (expected / MODULE).is_file() and not check:
                print("Keeping existing module", version, flush=True)
                continue
            built = compile_module(work, archive, version)
            if version == local_version():
                from relay.nginx import Instance
                from relay.egress import Target
                pushes = [Target(n, "rtmps://127.0.0.1:43003/g1-laboratory",
                                 "disabled-test-value", lab=True).push(43004 + i)
                          for i, n in enumerate(("youtube", "zap"))]
                with tempfile.TemporaryDirectory(dir=work) as prefix:
                    Instance(prefix, built / MODULE, pushes)
                print("Fedora nginx syntax and module load passed", flush=True)
            if not check:
                if expected.exists():
                    raise ValueError("Incomplete prior module directory. Preserve and inspect it separately.")
                built.rename(expected)
        if not check and not (BUILD / RTMP).exists():
            mod.rename(BUILD / RTMP)
    print("Rehearsal complete. Existing modules kept." if check else "Offline packaging inputs ready.")


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--fetch", action="store_true", help="Download only missing pinned public inputs")
    parser.add_argument("--check", action="store_true", help="Compile in a disposable directory and keep prior modules")
    options = parser.parse_args()
    build(options.fetch, options.check)
