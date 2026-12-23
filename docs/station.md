# Lightning Goats Stream station

The permanent deployment is installed. The normal state is **standby**. HOME passes one connection from the paired Shield and verifies the LG1 status over WireGuard. LG1 opens its media listener only for pairing, a private check or an explicitly armed window. A host reboot or relay service restart disarms it. There is no automatic broadcast at sunrise.

## Start a supervised broadcast

1. Wait for camera power. On the TV open **Lightning Goats Stream → Camera preview**. Verify current video, ticker, both receiving codes and sound. A fresh preview starts with the TV muted. Camera audio goes to viewers even if TV sound is muted.
2. Keep the prior OBS publisher and other announcement watchers off. Confirm the desired broadcast, visibility, matching reusable key, auto-start and auto-stop settings in YouTube Studio. A public lookup cannot see every private or unlisted broadcast. Check available zap.stream credit. Basic currently uses unencrypted RTMP from LG1 to zap.stream. On that final leg the key and video are exposed on the network.
3. In the Fedora project directory run the following. The example arms a four-hour window. Choose 2–720 minutes, measured from arming. Use the remaining supervised daylight time. There is no automatic sunset calculation.

```sh
./tools/stream status
./tools/stream public-status
./tools/stream arm --minutes 240
```

Check for paired, fresh and both destinations enabled. Before arming expect no publisher, no live signal and no unresolved goal. Confirm on the laptop only after checking these conditions. The laptop may disconnect once the relay is ready. A timing limit is also enforced by the Shield. The app never receives a provider key.

4. On the TV press **OK → Left → Go live… → OK**. Review both providers, camera audio, notes and the plaintext warning. Select **Start broadcast** and press OK. Back hides the panel. Leave the app visible. See [remote controls](operator.md).
5. Verify independently in YouTube Studio and zap.stream. Check motion, current HTML and ticker, legible QR codes, audio and synchronization. Run `./tools/stream status` again. A pending route becomes accepted only after both transports report publish acceptance and sustained sends for five seconds. The watcher stays disarmed during that initial check. If the first candidate fails for 40 seconds the relay drops that candidate and closes. Recheck the saved route flags before another attempt.
6. To check viewer playback from Fedora, run `.private/venv/bin/python tools/verify_provider.py`. This samples public HLS into memory and reports counts under `evidence/viewer-*.json`. It never pays a code. Payload comparisons use the last verified private dual-output frame. A newly rotated code needs a fresh reference. A missing public rendition, unsupported origin or lookup failure leaves playback unverified. Check viewer players directly.
7. Use **Pause streaming** to keep the preview. Resume requires a fresh confirmation and may create a new YouTube broadcast. To end the window stop sending on the TV, then run `./tools/stream disarm`. That command also works as a host emergency stop. Check both providers are ended and end the broadcast in Studio if necessary. Leave HOME running through goal retirement.

## Status and recovery

- `./tools/stream status` reports flags only. A fresh heartbeat confirms the service loop is running. `armed` permits a deliberate TV start. `publisher` means LG1 received the media. HOME's `live` signal also needs both recent provider sends and acceptance indications. These flags cannot prove viewer playback.
- HOME uses the authorized encrypted announcement client through systemd and the existing bunker. It checks public YouTube discovery and the actual broadcast ID, prepares one 10,000 sat goal and one announcement per ID, and updates the provider-owned live event with the goal and thumbnail. It does not create a second live activity. The goal and announcement use a private signed outbox. Metadata refreshes on a 20-minute interval. Three confirmed offline checks are needed for goal retirement. Lookup failures and missing relay status remain unknown. Preserve the outbox and pending state on restart. Check the public note, goal, playback event and retirement independently on the first real broadcast.
- A stale heartbeat, missing HTML, unavailable camera, unexpected provider, duplicate broadcast or unretired goal calls for a hold. Resolve it before arming. A lost relay process requires manual rearming. The foreground TV workflow and service startup have separate lifetimes.
- To replace the reusable key while disarmed, run `./tools/stream youtube-save`. Enter only the key at the hidden terminal prompt. The value travels via verified SSH directly to an owner-only LG1 candidate. The unrelated `youtube-set` command only provisions the old temporary trial. Use `./tools/stream sync-zap` to refresh the Basic route from HOME using the approved signed account request. It goes over the mutually authenticated connection to LG1. Both operations preserve the other destination. Recheck status. Account checks can time out, in which case verify the prior state before retrying.
- Pairing was completed on the installed Shield. Do not enroll it again on normal launches. For loss or replacement, disarm, revoke on LG1 with `python3 -B studio.py revoke` from the installed LG1 bundle, then forget the relay in TV Settings. Use `./tools/stream enroll` with a verified, authorized network ADB connection for a new pairing and compare the fingerprint physically. No test-window firewall command is needed.

## Services and isolation

| Host | Unit | Purpose |
|---|---|---|
| HOME | `lightning-goats-passage.service` | Shield LAN source only, TCP 31935, opaque TLS through to LG1 |
| HOME | `lightning-goats-announcer.service` | Separate Nostr client process, publisher status and outbox |
| LG1 | `lightning-goats-relay.service` | Standby, mutual TLS status on TCP 31936, supervised ingress on TCP 31935 |

LG1 accepts these two ports only from HOME’s WireGuard address on the WireGuard interface zone. The dedicated media prefix uses a separate nginx process with loopback RTMP and stats, a one-use publication ticket, no playback, no access log and two independent provider transports. Existing nginx, HLS proxy, receive, bunker, overlay, OBS and routing configurations remain separate. Neither SSH nor Fedora carries live video.

Each host uses its existing unprivileged station account and owner-only directories under `~/.lightning-goats-shield/`. The service unit's WorkingDirectory selects a versioned bundle under `staging/`. Server credentials, private network settings, outbox and certificates are outside the bundle. Host TLS keys stay on their origin host. The station copies neither the signer identity key nor the announcement client to the Shield or LG1.

## Build and offline verification

On Fedora use the [build guide](build.md), a C toolchain, nginx 1.30.8, the matching development libraries, OpenSSL, patch, make, GnuPG and nak. Build inputs are pinned in `tools/build_relay.py` and `tools/prepare_watcher.py`. The second module targets LG1 nginx 1.30.9. Check compatibility again on upgrade.

```sh
.private/venv/bin/python tools/build_relay.py --fetch
.private/venv/bin/python tools/build_relay.py --check
.private/venv/bin/python -m unittest discover -s tests
.private/venv/bin/python tools/check_watcher.py
.private/venv/bin/python tools/stage_bundle.py home
.private/venv/bin/python tools/stage_bundle.py lg1
```

On an already initialized, **disarmed** station, `.private/venv/bin/python tools/check_station.py` runs an eight-second synthetic HOME → LG1 private rehearsal with a separate lab namespace and two loopback TLS receivers. Fedora decodes the returned synthetic data and checks every payload against its input. This does not start the Shield or sign anything.

## Installation and rollback

For an authorized fresh station only, run `./tools/stream setup`, `./tools/stream stage` and `./tools/stream link`. A first link can pin the identities but fail the connectivity probe before firewall provisioning. Check both public certificates. Use the staged HOME `python3 -B studio.py signer-profile` with verified public identities, signer relays and the existing encrypted credential's basename. Never supply a private key. The installer expects the same host firewall managers and network layout as this deployment. It refuses to overwrite existing units. On each host, from the checked bundle, as the station owner, run the following only for the initial approved installation, LG1 first.

```sh
python3 -B -c 'from studio import integrity; from relay.install_station import install; print(install(integrity()))'
```

Staging updates changes the laptop release selection but leaves installed services on the previous directories. Preserve those directories and the matching laptop release files. Review unit paths and hashes and perform any switch during a disarmed maintenance interval. Keep the private station data and original signing identity. Check the standby signal after switching. Never restart system nginx to update this relay.

To withdraw the installed services, first disarm and confirm retirement. On HOME use `sudo systemctl disable --now lightning-goats-announcer.service lightning-goats-passage.service`. On LG1 use `sudo systemctl disable --now lightning-goats-relay.service`. Verify the private ports closed. Only remove the exact owned allowances. On this installation all five rule entries were newly created, including the two runtime and two permanent LG1 entries. From each installed bundle inspect `relay.install_station.firewall` against its private network profile before using the matching removal commands. Preserve any subsequently shared rule. No reload of the system web proxy or firewall is needed. Use the previously accepted LG1 routes only after review via `python3 -B studio.py restore` while disarmed. Never resume OBS while this publisher or watcher can still act.
