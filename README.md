# Lightning Goats Shield · G1

A private Android TV experiment for the NVIDIA SHIELD TV Pro. It takes one RTSP/TCP session, decodes H.264 or HEVC to an external GLES texture, draws the 1080p program once, and shares that result with a detachable TV preview and a hardware AVC encoder. Fedora receives and verifies the compressed AVC and AAC stream independently.

**Read [the current decision and evidence index](docs/status.md) before using this build.** The debug app starts idle. The only allowed publisher is the private G1 test sink. There are no production destinations, signing services, background watchers, management servers or camera settings operations.

## Run from Fedora

Use [the pinned build instructions](docs/build.md) for a new workstation. Use the operator account with the existing paired Shield. If multiple Shields are authorized, set `ANDROID_SERIAL` privately to the intended network ADB target first. Do not paste addresses, passwords, serials or camera URLs into a command or issue.

```sh
./gradlew assembleDebug test lint
./tools/shield-poc doctor
.private/venv/bin/python -m unittest discover -s tests -v
./tools/shield-poc check-transport
./tools/shield-poc run --profile fixture --suite smoke --transport reverse
```

The smoke uses device-scoped ADB reverse mappings and loopback media sockets. The command installs the distinct debug package, launches the test, stops it and removes the mappings it owns. A smoke result is always insufficient for qualification. For a short AVC-only diagnostic, `./tools/shield-poc check-mux` muxes a synthetic clip on the Shield, independently decodes it on Fedora and deletes both working copies.

Configure the camera once with `./tools/shield-poc configure` in a private terminal using an existing read-only account. The local file `.private/instar-private.json` must belong to the operator with owner-only permissions. The camera command challenges the exact installed build with fake credentials and requires an independent decode before inspecting any real track. It inspects 12, 11 and 13 one at a time and uses only 12 and 11 for the timed tests.

### One-command LAN retest on the operator laptop

On this Fedora workstation, after authorizing the two temporary rules, use a private terminal as the normal operator. With no other G1 trial or access lease active, run

```sh
./tools/shield-poc qualify-lan --temporary-firewall
```

This keeps both suites on the same APK, verifies its installed bytes and prints the combined report. Only the two scoped system firewall commands use sudo. Authenticate on Fedora when prompted, including at cleanup if required. The three-hour expiry still applies if the command is interrupted. When access is already available, omit the flag. The command records measured failures, continues to the second suite when safe and exits nonzero on a failed or unverified suite. Report physical observations for A, C and D during each active interval as described below.

### Individual suites

For a trusted LAN that already admits the paired Shield to the private test ports, the revision 1.1 commands are

```sh
./tools/shield-poc run --profile fixture --suite baseline
./tools/shield-poc run --profile instar-private --suite qualification
./tools/shield-poc report --latest
```

**If Fedora requires administrator authentication**, run `./tools/shield-poc lan-access` once from the operator's local terminal after obtaining approval, then use the plain LAN commands above. This prompts locally for only the stock firewall-cmd operation, never privileged ADB. The two Shield-specific runtime entries expire automatically in three hours. Run `./tools/shield-poc lan-access --close` to verify early removal when testing finishes. A pre-existing identical rule is left alone. Existing access can be used without the flag below.

Where the normal operator can change firewalld rules directly, an approved run can instead add `--temporary-firewall`. The option limits access to one directly attached Shield IPv4 address and the local receiver address. It uses only the ports needed during that trial, TCP 18554 for the fixture and TCP 21935 for the sink. Each new rule expires automatically and is removed and re-queried on exit. Both methods are opt-in, runtime only, and limited to the FedoraWorkstation zone.

```sh
./tools/shield-poc run --profile fixture --suite baseline --temporary-firewall
./tools/shield-poc run --profile instar-private --suite qualification --temporary-firewall
./tools/shield-poc report --latest
```

Keep the laptop awake. Collection and all-frame analysis take several hours. A includes the first five measured minutes and a thirty-minute flash/tone interval. B runs ten minutes each with preview, encoding and both. E detaches and reattaches ten times, opens the app's TV settings, briefly unmutes the synthetic tone, slows preview, and interrupts only the test endpoints. C measures the real 1080p stream for one hour. D measures the 1440p main stream downscaled to 1080p for fifteen minutes. A, B, C and D exclude a measured ten-second warm-up. When testing, `camera-smoke` or `faults` can isolate short failures.

### Diagnostic transports

The default `lan` mode has the Shield open both test connections to Fedora. Two optional transports isolate connection and timing problems. Neither can qualify normal Shield-initiated delivery. The harness never silently changes transport.

- `--transport reverse` sends the test media over device-scoped ADB reverse mappings. This is useful for startup checks. ADB congestion can delay both media and telemetry.
- `--transport fedora-connect` sends the same media directly on the private LAN. Only the initial TCP connection direction changes. The Fedora fixture and receiver wait for a fresh G1 app announcement over the paired control socket. They connect to a short-lived app socket bound to the Shield's LAN address, limited to the Fedora peer on TCP 18554 for the synthetic fixture and 21935 for RTMP. Both parties check a fresh challenge using a per-run key before the test protocol starts. The app closes the listener on connection or timeout. The mode makes no firewall change, accepts no remote control over the media sockets and never listens for a camera connection. The Shield still opens the real camera session itself.

For the direct LAN diagnostic use `./tools/shield-poc run --profile fixture --suite smoke --transport fedora-connect`. Use the same explicit transport flag on both timed suites for a matching diagnostic report.

## TV controls

For a manual session after building the APK, run `./tools/shield-poc preview` on Fedora, then select Start preview within two minutes. The host supplies the synthetic loopback fixture. This mode never encodes or publishes. `./tools/shield-poc check-controls` exercises the same buttons with D-pad key events while this package has focus.

The host starts each timed trial automatically. Center on the remote shows controls. Back hides settings or the panel. Stop releases the session. Detach preview removes the TV surface while the program continues. Local audio starts muted. The magenta and cyan strip belongs only to the TV. Program counters, QR values, clock, moving dot, progress and feed demo are intentionally encoded. Leaving the app stops visible or camera trials. The supervised synthetic encode-only interval may continue under the screen saver using a time-limited foreground upload with a Stop action.

For a physical observation during an active A, C or D interval, run the following in a second terminal using the actual trial and observation. Choices for `--state` are `smooth`, `stuttering` and `absent`. Choices for `--strip` are `yes`, `no` and `unknown`.

```sh
./tools/shield-poc observe --trial C --state smooth --strip yes
```

## Evidence and privacy

- `evidence/<UTC>-<suite>/report.md` and `report.json` contain redacted per-trial results. `report --latest` combines the two completed suites in `evidence/g1-decision.md` and `.json` only if their APK hashes and transport match.
- The private trial folder contains arrival and telemetry logs, component/format inventory, and at most five JPEG samples from the first capture. Do not publish these folders. The receiver caps recording at 2.8 GB per trial and requires 4 GB free. It removes verified working FLVs after analysis. An interrupted or incomplete verification must be reviewed before discarding its bounded capture.
- A trial uses one random, single-use laboratory route. The publisher requires a matching RTMP handshake before it sends commands or camera data. The sink accepts only its test peer. There is no forwarding, production namespace or watcher interface. RTSP and RTMP are cleartext inside the trusted test LAN. Keep the LAN isolated.
- See [measurement details](docs/measurements.md), [reference compatibility](docs/references.md), [licensing](docs/notices.md) and [rollback](docs/status.md#rollback).
