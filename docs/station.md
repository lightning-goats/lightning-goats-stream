# Lightning Goats Stream station

The normal state is **ready and off air**. The paired Shield can send directly to LG1 over WireGuard or pass the same encrypted stream through HOME. HOME verifies LG1 status separately on both paths. LG1 maintains its private listener whenever configured, paired and free of maintenance holds. No daily laptop step, 12-hour cutoff or automatic sunrise broadcast is involved. A service restart returns to readiness and requires a new TV confirmation to resume sending.

## Start a supervised broadcast

Before opening the camera, use **Settings → Bitrate** to change the shared video target. The Shield saves your selection. Both destinations receive the same 1080p30 AVC stream at the selected fixed or adaptive rate, plus 128 kbps AAC and transport overhead. To change it later, stop the session first. Pause and resume keep the encoder and selected mode. Upgrade LG1 before the app because earlier relays reject unrecognized rates.

1. Wait for camera power. On the TV open **Lightning Goats Stream → Camera preview**. Verify current video, ticker, both receiving codes and sound. A fresh preview starts with the TV muted. Camera audio goes to viewers even if TV sound is muted.
2. Keep the prior OBS publisher and other announcement watchers off. Confirm the desired broadcast, visibility, matching reusable key, auto-start and auto-stop settings in YouTube Studio. A public lookup cannot see every private or unlisted broadcast. Check available zap.stream credit. Basic currently uses unencrypted RTMP from LG1 to zap.stream. On that final leg the key and video are exposed on the network.
3. From preview press **OK → Left → Go live… → OK**. Review the destination names, camera audio, notes and plaintext warning. Select **Start broadcast** and press OK. The choice defaults to Cancel. Back hides the panel. Keep the app open. See [TV power and remote controls](operator.md#turning-off-the-tv). Turning off the TV can leave you live.
4. Use **Pause streaming** to keep the preview. Resume requires a fresh confirmation and may create a new YouTube broadcast. Stop on the TV to finish. An open-ended broadcast tolerates up to three minutes without a fresh camera frame. In v33 the last picture stays visible for 15 seconds, with a small pause label and the live HTML overlay. See [signal recovery](operator.md#signal-loss-during-a-live-broadcast-v33). Loss of the very first picture has a separate startup timeout. The relay remains ready and the next start is manual. Check both providers are ended and end the broadcast in Studio if necessary. Leave HOME running through goal retirement.

## Adaptive video

Select **Settings → Bitrate → Auto 2.5–4 Mbps** before preview. This is the default on new installations. Upgrades preserve fixed rates, including 4 Mbps. The single AVC encoder starts at 4 Mbps. Both destinations receive identical media. Changing the target uses Android MediaCodec without changing the resolution, frame rate, audio, HTML or RTMP connection. The initial RTMP metadata stays at 4 Mbps. Check Settings during a stream for the current encoder target. A rejected adjustment disables further changes for that encoder session.

Auto tracks the oldest queued packet and overdue LG1 acknowledgements. LG1 acknowledges about every megabyte. The timer starts after enough bytes have been written for an acknowledgement to be due. It sees congestion hidden by intermediate buffers but cannot measure viewer playback or either downstream provider.

- After 500 ms at or above 700 ms of delay, or immediately at 1.3 s, step down through 3.5, 3 and 2.5 Mbps. The normal cooldown is 1.5 s. At 2.4 s or a queue overflow, go straight to 2.5 Mbps.
- In v32, three consecutive reports of sustained backlog on an active provider cause a one-step reduction. A second reconnect within a minute can reduce the target to 3 Mbps or lower. These adjustments have a ten-second cooldown. An offline destination alone cannot force a reduction. The optional 5 Mbps boost requires fresh clear reports from both destinations.
- Starting with v18, recovery below 4 Mbps takes 30 seconds per step. The optional 4 to 5 Mbps step takes 120 seconds. Local queue delays above 200 ms must stay below 700 ms, last less than one second each and occupy at most 25% of the interval. The queue must drain to 200 ms or less before the rate increases. An LG1 acknowledgment overdue by more than 200 ms, a sample gap over one second, an overflow or a breached limit restarts qualification. A connection change or rate change also resets qualification. The higher ceiling remains experimental.
- To revert, stop the program and select fixed 4 Mbps, or 3 Mbps for additional headroom. Other fixed options are 1.5, 2, 2.5, 5 and 6.8 Mbps.

For an isolated hardware check, select Auto 2.5–4 and leave the TV in standby inside the app. Run `.private/venv/bin/python tools/check_adaptive.py` on the configured workstation, optionally with `--deep` for uplink congestion or `--provider` for simulated zap.stream backlog. The test uses a disposable lab grant, an RTSP fixture and two loopback receivers. It ends the test and leaves the TV off air.

### v29 bitrate recovery

Only the optional 4 to 5 Mbps promotion tolerates up to two isolated late
acknowledgments per 120-second window. Each must stay below 450 ms overdue,
at least ten seconds apart, followed by five clean seconds before promotion.
The existing downshift, overflow and provider congestion checks still apply.
Recovery at lower rates retains the 200 ms acknowledgment limit.

## Private performance history (v29)

After the LG1 upgrade, run `./tools/stream history` to read the last 24 hours
of broadcast counters as CSV. The command uses the existing verified SSH
path and needs no Shield connection. A header alone means there are no recent
samples. Keep exports private because they reveal broadcast times.

- Each row represents a UTC minute since the Unix epoch. Missing values are
  -1. The ten-second video rate fields are zero until a full window completes.
- The Shield sends eleven integer counters at most once per five seconds over
  the paired transport. The relay consumes them locally. An older app can
  still send video and an older gateway receives no extra control messages.
- Target, encoded and sender rates are video-only kb/s. Provider rates are
  recent application writes including audio and protocol overhead. They do
  not establish viewer playback. Unsent queue peaks are bytes. Retransmissions
  count observed Linux TCP segments on each outgoing provider connection,
  accumulated across connections in the relay process.
- Camera holds, held frames, missed slots, discarded video packets, overflows
  and retries are cumulative for the Shield program. A restart resets them.
  Missed slots indicate rendering gaps. Discarded video includes startup and
  reconnect filtering before a fresh IDR. It excludes unknown delivery after
  a failed socket write. The acknowledgment and queue columns retain the
  highest sampled delay in each minute. Queue delay includes overdue ACKs.
- The relay counts holds, resumes and video watchdogs since relay startup.
  Slate seconds are approximate one-second observations in the current minute.
  The relay samples the provider queues once a second and saves a rolling
  record about every ten seconds and on return to idle. A late sample or a
  restart may miss a brief event. The history uses owner-only files under the
  private LG1 station directory and expires old records while the relay runs.
  It stores no camera footage, audio, overlay content, addresses or credentials.

## Upload buffering

The relay sender paces large keyframes in small writes. Starting in v18 it can save up to 32 KiB of unused sending capacity between healthy media frames. The sustained pacing rate stays at 115% of the selected ceiling plus audio allowance, calculated as `(ceilingKbps + 200) * 115 / 100`. A write lasting at least 10 ms, an idle interval over 100 ms, a new connection, a frame queued over 200 ms, an overdue acknowledgment beyond 200 ms or a relay status receipt older than two seconds clears credit. Upload diagnostics keep strict spacing.

The relay queue holds up to 320 audio and video packets or four seconds, whichever comes first. This is a limit on backlog. The sender does not wait for the queue to fill. During connection setup and backoff it discards frames and requests a fresh keyframe when connected.

On a queue overrun the sender discards stale frames and requests a new keyframe without intentionally disconnecting LG1. Viewers may see a skip. The sender keeps the original timeline and discards late audio before that keyframe. Socket failures and missing relay receipts still cause retries. If the path consistently falls behind, reduce the shared bitrate or switch to HOME off air.

## HOME and LG1 networking

On the installed HOME passage, the service override `35-media-bbr.conf` selects a dedicated passage bundle and sets `LG_MEDIA_BBR=1`. Only the outgoing TCP socket to LG1 requests BBR. If the kernel refuses the setting, the passage continues using the default. The OS default and incoming socket stay on CUBIC. The kernel module loads through `/etc/modules-load.d/lightning-goats-media.conf`. The announcer has a separate bundle and needs no restart. Preserve both release selections when upgrading the station. The installer does not automatically create this optional override.

From the workstation run `.private/venv/bin/python tools/media_network.py --samples 10` to inspect both hosts every two seconds. The report omits addresses and keys and includes socket queues in bytes, RTT in milliseconds, congestion control and cumulative retransmitted bytes where available. LG1 currently uses BBR and fq. The provider sockets are present only during a broadcast. The report labels the two distinct ports for YouTube and plaintext Basic zap.stream. When provider identification is ambiguous it reports TLS without a provider label. A growing send queue on only one provider merits investigation of that leg.

For a supervised off-air comparison run `.private/venv/bin/python tools/home_cc_test.py` with BBR loaded. It sends about 158 MB of disposable data through existing host-key-verified SSH sessions, alternating congestion controls on HOME's outbound WireGuard connection. It uses eight transfers, with 25 seconds of offered load each. No new listener, forwarding of an SSH agent or media publication is involved. Do not start a broadcast during this test.

To roll back on this installation, verify both services are idle from the streaming perspective and stop any test uploads. Remove only the dedicated passage override and module-load file above after confirming ownership. Reload systemd, restart only `lightning-goats-passage.service` and verify its original working directory and listener. The old release remains on disk. No reboot or forced kernel module removal is required.

## Direct LG1 and HOME fallback

**Direct LG1** sends one encrypted program from the Shield to LG1. HOME continues serving the HTML page, checking both destinations and managing Nostr. The streaming APK contains no VPN implementation or VPN key management. Open the official WireGuard app separately to manage the tunnel. Use a single LG1 host route and include only Lightning Goats Stream. The camera and HTML stay on the LAN. Both paths verify the paired LG1 certificate and use the same publisher credential.

- While off air, enable the profile in WireGuard and approve Android VPN access for that app. Keep always-on VPN and lockdown off. Return to Lightning Goats Stream with preview stopped. In **Settings → Use direct**, wait for a successful LG1 check. The app requires an active Android VPN with the paired LG1 /32 and binds media sockets to its private address. It checks again on reconnect. No video is sent by this check.
- To return to HOME, stop preview and choose **Settings → Use HOME**. Switching routes or exiting the broadcaster leaves an external VPN under its owner's control. Turn it off separately in WireGuard if desired. If the tunnel is down, direct checks fail and no automatic publisher starts. The saved bitrate is independent of the route.
- For an off-air comparison with Direct LG1 selected and the app open, run `.private/venv/bin/python tools/direct.py compare` from Fedora. This sends 4.8 MB of disposable data per path over the paired TLS connection, with simulated 200 kB keyframe bursts at a nominal 3.2 Mbps total. Expect about 12 seconds per path and some intentional pacing delay. LG1 acknowledges each 400 kB and discards the bytes before the publish path. A successful comparison measures transport only. It cannot verify playback or predict prolonged congestion.
- From Fedora run `.private/venv/bin/python tools/direct.py status`. A handshake proves the tunnel has exchanged packets. A positive direct check count confirms an authenticated preflight since relay startup. While sending, check **direct_socket**, **publisher** and both **sending** flags. The socket closes after an idle preflight. Verify actual playback independently.

### First-time setup on an existing paired station

Keep the regular HOME pairing. The optional peer installer is specific to this station's wg-quick wg0 IPv4 /24 and firewalld setup. Skip initial provisioning if this peer already exists. For a new station, run `.private/venv/bin/python tools/direct.py check --endpoint HOST` privately to view proposed public peer settings. Create a standalone profile with a fresh VPN key, the client /32, MTU 1280, no DNS override, the server public key and endpoint, 25-second keepalive and only the server /32 in AllowedIPs. Restrict IncludedApplications to `org.lightninggoats.shield.poc`. Keep the private key on the device. After deployment approval, install only the client public key off air using `tools/direct.py install --endpoint HOST --public-key-file PATH` with the same Python interpreter. Keep the assigned address reserved. The peer is managed separately from wg0.conf.

Load the direct-capable relay release off air after installing the peer. The relay reads the additional source from its private direct.json at startup. Only the media listener gains this source. Existing HOME enrollment, status and signing paths stay unchanged. The dedicated systemd unit checks the firewalld drop rules before adding the peer. For a lost Shield, disable and stop lightning-goats-shield-peer.service on LG1, verify the peer is absent, and revoke the paired publisher separately. Keep the filtering rules until the peer has been removed. Replacing keys or changing the endpoint requires reprovisioning.

## Optional laptop checks

Use `./tools/stream status` to inspect the station and `./tools/stream public-status` to check discovery before a broadcast. The old daily arming command has been removed. Public discovery is now a manual check. Keep competing publishers off. Only one paired publisher can enter LG1 at a time.

- Verify independently in YouTube Studio and zap.stream. Check motion, current HTML and ticker, legible QR codes, audio and synchronization. Run `./tools/stream status` again. A pending route becomes accepted only after both transports report publish acceptance and sustained sends for five seconds. The watcher stays disarmed during that initial check. If both destinations cannot be confirmed during 40 seconds of continuous sending, LG1 enters maintenance hold and retains a previous accepted configuration when available. Recheck the saved route flags before another attempt.
- To check viewer playback from Fedora, run `.private/venv/bin/python tools/verify_provider.py`. This samples public HLS into memory and reports counts under `evidence/viewer-*.json`. It never pays a code. Payload comparisons use the last verified private dual-output frame. A newly rotated code needs a fresh reference. A missing public rendition, unsupported origin or lookup failure leaves playback unverified. Check viewer players directly.
## Announcement discovery

If the ordinary lookup cannot provide a usable live status, HOME checks the public Live tab for the pinned Lightning Goats channel. It requires a unique live card with matching content and watch IDs. For retirement the fallback requires an explicit archived card for the same ID. An empty page, a challenge or a different channel cannot authorize a post or retirement.

The NIP-46 client uses HOME’s configured signing routes independently of public event discovery and publication. Preserve the private signed outbox and per-video markers across upgrades. If publication is delayed, check the announcer status and its fixed failure categories before attempting a manual post. Never paste signer output into a ticket.

## Status and recovery

- `./tools/stream status` reports flags only. A fresh heartbeat confirms the service loop is running. `armed` permits a deliberate TV start. `publisher` means LG1 received the media. HOME's `live` signal also needs both recent provider sends and acceptance indications. These flags cannot prove viewer playback.
- HOME uses the authorized encrypted announcement client through systemd and the existing bunker. It checks public YouTube discovery and the actual broadcast ID, prepares one 10,000 sat goal and one announcement per ID, and updates the provider-owned live event with the goal and thumbnail. It does not create a second live activity. The goal and announcement use a private signed outbox. Metadata refreshes on a 20-minute interval. Three confirmed offline checks are needed for goal retirement. Lookup failures and missing relay status remain unknown. Preserve the outbox and pending state on restart. Check the public note, goal, playback event and retirement independently on the first real broadcast.
- A stale heartbeat, missing HTML, unavailable camera, unexpected provider, duplicate broadcast or unretired goal calls for a hold. Use TV Settings → **Hold broadcasts** for a local hold. For host maintenance or emergency shutdown run `./tools/stream disarm`. This persists on LG1 across restarts. After resolving the cause, use `./tools/stream release` to restore readiness. Neither release starts a broadcast. The foreground TV workflow and service startup have separate lifetimes.
- To replace the reusable key while disarmed, run `./tools/stream youtube-save`. Enter only the key at the hidden terminal prompt. The value travels via verified SSH directly to an owner-only LG1 candidate. The unrelated `youtube-set` command only provisions the old temporary trial. Use `./tools/stream sync-zap` to refresh the Basic route from HOME using the approved signed account request. It goes over the mutually authenticated connection to LG1. Both operations preserve the other destination. Recheck status. Account checks can time out, in which case verify the prior state before retrying.
- Pairing was completed on the installed Shield. Do not enroll it again on normal launches. For loss or replacement, disarm, revoke on LG1 with `python3 -B studio.py revoke` from the installed LG1 bundle, then forget the relay in TV Settings. Use `./tools/stream enroll` with a verified, authorized network ADB connection for a new pairing and compare the fingerprint physically. No test-window firewall command is needed.

## Services and isolation

| Host | Unit | Purpose |
|---|---|---|
| HOME | `lightning-goats-passage.service` | Shield LAN source only, TCP 31935, opaque TLS through to LG1 |
| HOME | `lightning-goats-announcer.service` | Separate Nostr client process, publisher status and outbox |
| LG1 | `lightning-goats-shield-peer.service` | Optional restricted WireGuard peer for direct media |
| LG1 | `lightning-goats-relay.service` | Standby, mutual TLS status on TCP 31936, supervised ingress on TCP 31935 |

LG1 accepts both ports from HOME’s WireGuard address. The optional dedicated Shield peer can reach only TCP 31935 on LG1. Its other destinations and forwarding are blocked. The dedicated media prefix uses a separate nginx process with loopback RTMP and stats, a one-use publication ticket, no playback, no access log and two independent provider transports. Existing nginx, HLS proxy, receive, bunker, overlay, OBS and routing configurations remain separate. Neither SSH nor Fedora carries live video.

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

Staging updates changes the laptop release selection but leaves installed services on the previous directories. Preserve those directories and the matching laptop release files. Review unit paths and hashes and perform any switch during a disarmed maintenance interval. Keep the private station data and original signing identity. Check the idle signal after switching. The deployed LG1 service selects the current bundle through `30-tv-remote.conf` in its systemd drop-in directory. Roll back only while held by reverting this drop-in, reloading the systemd manager and restarting the dedicated relay. The earlier service uses timed sessions and requires its matching laptop tools. Never restart system nginx to update this relay.

To withdraw the installed services, first disarm and confirm retirement. On HOME use `sudo systemctl disable --now lightning-goats-announcer.service lightning-goats-passage.service`. On LG1 use `sudo systemctl disable --now lightning-goats-relay.service`. Verify the private ports closed. Only remove the exact owned allowances. On this installation all five rule entries were newly created, including the two runtime and two permanent LG1 entries. From each installed bundle inspect `relay.install_station.firewall` against its private network profile before using the matching removal commands. Preserve any subsequently shared rule. No reload of the system web proxy or firewall is needed. Use the previously accepted LG1 routes only after review via `python3 -B studio.py restore` while disarmed. Never resume OBS while this publisher or watcher can still act.

### v31 disconnect diagnostics

The private LG1 relay journal and health snapshot include numeric `last_end`
codes. Zero means no recorded end since launch. On the Shield leg, 1 means
stop, 2 planned break, 3 timeout, 4 transport loss, 5 forwarding failure and
6 invalid media or protocol. Check watchdog counts alongside transport loss.
For each provider, 1 means connection setup failed. The tens digit indicates
traffic from nginx to provider (1) or provider to nginx (2). The units digit
indicates EOF (1), read timeout (2), write timeout (3), read error (4) or
write error (5). These describe the observed socket event. They cannot
establish why the remote peer closed. The paired Shield reports queue and
receipt counters once per second. The 24-hour history retains minute peaks.
