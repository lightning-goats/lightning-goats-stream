# Lightning Goats Stream

Open **Lightning Goats Stream** in Apps on the NVIDIA SHIELD TV Pro. Look for the orange goat logo. Select **Camera preview** to watch privately. The operator’s saved profile uses the camera’s 1080p track and the real HTML page alone. Starting or resuming a broadcast requires a paired relay and confirmation on the TV.

The [preview release](https://github.com/lightning-goats/lightning-goats-stream/releases) includes the debug APK and its SHA-256 checksum. Camera profiles, pairing data, provider credentials and raw test recordings stay local. Paths under `evidence/` in the documentation refer to local test artifacts.

| On the remote | Result |
|---|---|
| OK during preview | Open the local controls. The focused button is orange. |
| Settings → Bitrate | Before preview, select Auto 2.5–4 Mbps (default), Auto 2.5–5 Mbps, or a fixed rate. [How Auto works](docs/station.md#adaptive-video). |
| Go live… | Check the displayed destinations and audio policy. Cancel has initial focus. Choose Start broadcast deliberately. |
| Pause streaming or Play/Pause while sending | Disconnect both destinations. Keep the camera, HTML and local audio running. |
| Resume… | Check the relay again and confirm a fresh send. A provider may treat the interruption as a new broadcast. |
| Mute TV or Unmute TV | Change local sound. The broadcast still contains the camera audio. |
| Back | Close a dialog, settings or controls first. Back from a clean view or standby closes the task. Live exit requires confirmation. |
| Exit | Release camera and codecs, then return to the launcher. A fresh launch starts off air. |
| Settings → Update break | Keep a compatible relay sending a labeled slate for up to 60 seconds during an app update. [Update procedure](docs/operator.md#updating-the-shield-during-a-broadcast-v28-and-compatible-lg1). |
| Settings → Hold broadcasts | Block live starts across launches until a manual release. Private preview stays available. |

The Shield reads a single RTSP/TCP stream, decodes it in hardware, composites the WebView and camera at a shared 30 Hz target and encodes a single 1920×1080 AVC program with AAC. The Shield sends the encrypted stream [directly to LG1 over WireGuard or via HOME](docs/station.md#direct-lg1-and-home-fallback). A separate nginx process on LG1 forwards the same media to YouTube and zap.stream. HOME checks publisher activity and owns Nostr signing and publication. Fedora provides setup, test supervision and independent playback checks. No part of the broadcast needs a Fedora transcode or the OBS laptop.

The [Shield and HOME vision plan](docs/vision-plan.md) covers private GPU benchmarks, goat recognition and safeguards for future name tags. Vision remains disabled.

**Use the [operator guide](docs/operator.md) and [current evidence](docs/status.md).** This build supports [turning off the TV during a confirmed broadcast](docs/operator.md#turning-off-the-tv). Use Stop to go off air. Pressing Home or switching apps can end the broadcast. Full-day unattended operation remains unqualified. Private G1 test commands use a separate laboratory protocol and never start the real provider path.

## Installed station

Use [the permanent station runbook](docs/station.md). The paired relay stays ready across restarts. After daylight camera power-up verify the private picture and sound and confirm **Go live… → Start broadcast** on the TV. No laptop or daily timer is required. Stop on the TV or let sustained camera loss end the session. A new camera power-up never starts video automatically.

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

## Private test controls

For a synthetic session, run `./tools/shield-poc preview` on Fedora, then select Test preview within two minutes. The host supplies the synthetic loopback fixture. This mode never encodes or publishes. `./tools/shield-poc check-controls` exercises the same buttons with D-pad key events while this package has focus.

For two private mock destinations, use `./tools/shield-poc check-relay --profile fixture --seconds 45`. Use `./tools/shield-poc check-tv --profile fixture` for launcher, D-pad, audio, pause, cancel, resume, Back and Exit. Run with no other session in progress. Use a private camera profile only with the operator’s approval. Never navigate a live or already-paired session with camera test automation.

The host starts each timed trial automatically. Center on the remote shows controls. Back hides settings or the panel. Stop releases the session. Detach preview removes the TV surface while the program continues. Local audio starts muted. The magenta and cyan strip belongs only to the TV. Program counters, QR values, clock, moving dot, progress and feed demo are intentionally encoded. Leaving the app stops visible or camera trials. The supervised synthetic encode-only interval may continue under the screen saver using a time-limited foreground upload with a Stop action.

For a physical observation during an active A, C or D interval, run the following in a second terminal using the actual trial and observation. Choices for `--state` are `smooth`, `stuttering` and `absent`. Choices for `--strip` are `yes`, `no` and `unknown`.

```sh
./tools/shield-poc observe --trial C --state smooth --strip yes
```

## Evidence and privacy

- `evidence/<UTC>-<suite>/report.md` and `report.json` contain redacted per-trial results. `report --latest` combines the two completed suites in `evidence/g1-decision.md` and `.json` only if their APK hashes and transport match.
- The private trial folder contains arrival and telemetry logs, component/format inventory, and at most five JPEG samples from the first capture. Do not publish these folders. The receiver caps recording at 2.8 GB per trial and requires 4 GB free before each trial. The camera suite collects C and D consecutively and then verifies both recordings. It removes verified working FLVs after analysis. An interrupted or incomplete verification must be reviewed before discarding its bounded capture.
- A trial uses one random, single-use laboratory route. The publisher requires a matching RTMP handshake before it sends commands or camera data. The sink accepts only its test peer. There is no forwarding, production namespace or watcher interface. RTSP and RTMP are cleartext inside the trusted test LAN. Keep the LAN isolated.
- See [measurement details](docs/measurements.md), [reference compatibility](docs/references.md), [licensing](docs/notices.md) and [rollback](docs/status.md#rollback).
