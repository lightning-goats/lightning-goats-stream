# Lightning Goats Stream on Android TV

Open **Apps → Lightning Goats Stream** using the orange goat icon. The [banner](../evidence/20261222T230811Z-tv/banner.png) and [adaptive icon](../evidence/20261222T230811Z-tv/icon.png) were rendered by the installed app. Android TV discovers the app through its [Leanback launcher entry](https://developer.android.com/training/tv/get-started/create). Adding it to the home favorites row is optional. No launcher preferences are changed during installation.

## Everyday operation

- **Watch privately.** Select **Camera preview**. Check that the camera is moving, the HTML page is current, and both receiving codes appear when enabled. The picture uses camera track 12 at 1920×1080 and the approved HTML page. The ticker and video use the same 30 Hz target. The camera must be online. No encoder or provider connection is needed to watch.
- **Hear the camera.** Press OK to open controls. Choose **Unmute TV**. The TV starts muted for each fresh preview. Local mute never mutes the stream. The broadcast uses the actual camera microphone, converted from 16 kHz mono to AAC-LC 44.1 kHz stereo. The TV remote microphone is never used.
- **Start intentionally.** Check that nobody else is publishing, that the paired relay is armed for the correct providers, and that the test or live permissions cover the camera, audio, Nostr activity and cost. From preview press OK, then Left from **Stop preview** to **Go live…**. Verify the destination names, time remaining, notes policy and any plaintext warning. The initial choice is Cancel. Select **Start broadcast** only if all match. Back closes the control panel. A status receipt indicates delivery to the relay. Confirm viewer playback independently.
- **Pause output.** Press Play/Pause, or OK and **Pause streaming**. This cuts the network publishers, leaves the camera and HTML moving, and retains the TV sound setting. A detached preview is reattached. The providers can end a broadcast when input stops. A subsequent session can get a new YouTube ID. The interruption does not send a frozen frame or a holding slate.
- **Resume.** Choose **Resume…** or press Play/Pause again. Recheck destinations, then confirm. A short trial may already have closed its relay. The app cannot reopen an expired invitation or extend a host deadline. Resume then requires a new authorized host session.
- **Stop and leave.** **Stop broadcast** releases the camera too. To leave, select **Exit**, or press Back through settings and controls until the activity closes. While live, confirm **Stop and exit**. Otherwise the first Back on a clean preview returns to Android TV. A new launch is off air. The [Android TV navigation conventions](https://developer.android.com/training/tv/get-started/navigation) underpin the focus and Back handling.
- **Hold.** Settings → **Hold broadcasts** saves a local hold and pauses any real broadcast. Verify the hold before leaving the TV. **Release hold** permits manual confirmation again. It never starts a broadcast by itself.

The foreground app is designed for supervised use. Keep it open and the Shield awake during the stream. Home, switching apps or device sleep can end the camera session. TV-off, full-day endurance, reboot recovery and unattended scheduling are unqualified. No service on the OBS laptop is required, activated or replaced.

## Before a live window

1. **Verify exclusivity.** Make sure there is no existing YouTube or zap.stream broadcast or competing recovery process. Never stop or reconfigure another production service to make a test fit. Confirm the intended YouTube broadcast, visibility, ingest key, and start and stop behavior in [YouTube Live Control Room](https://support.google.com/youtube/answer/2907883?hl=en). A first test can reach real viewers. An unlisted stream can still be linked publicly by a watcher.
2. **Check the plan.** Confirm the intended zap.stream account and available credit. Basic can be billable. No balance top-up is implemented. The selected [YouTube RTMPS](https://developers.google.com/youtube/data/live/guides/rtmps-ingestion) route is TLS protected. If zap.stream advertises only RTMP, its final provider hop exposes the ingest key and media on the network. The supervised plaintext decision applies to exactly one trial. Confirm transport afresh before extending use. Keep provider keys off the Shield.
3. **Verify the preview.** Close the panel with Back. Confirm that you see the camera and real page alone. Use Settings to check rates, missed slots, HTML updates and video bitrate. A frozen camera, missing HTML, stale receiving codes or a wrong scene is a reason to stay off air. A late page can briefly be absent at startup.
4. **Confirm the route.** Shield opens one authenticated, certificate-pinned TLS connection through the HOME LAN pass-through to LG1 over WireGuard. LG1 runs a separate unprivileged nginx prefix and two independent outbound workers. No SSH forwarding is used. HOME checks LG1 over a separate mutually authenticated WireGuard socket. The laptop runs setup, supervision and independent verification. Once the supervised window is armed, the permanent services run independently of the terminal.
5. **Check real playback** on both destinations after starting. Verify the moving scene, camera sound, synchronization, HTML, ticker and QR readability without initiating payments. On HOME check receipt of the correct YouTube ID, the one standard goal, one announcement, the existing zap.stream event update and eventual retirement. A provider response alone cannot establish viewer playback.

## Local setup

Use the [build and install guide](build.md). Preserve the signing key, application ID and app data for an in-place update. The tested [APK](../app/build/distributions/lightning-goats-stream-1.1-debug.apk) and [SHA-256](../app/build/distributions/lightning-goats-stream-1.1-debug.apk.sha256) are local artifacts. Android release signing is a separate operator process. The debug app has a scoped shell-only test socket. Disable Network debugging when finished.

The installed station is already paired. Use [the station runbook](station.md) for everyday broadcasts. The following setup is for first installation only. It uses the following commands with the paired TV idle. Skip camera provisioning on a TV that already has the intended profile.

```sh
./tools/shield-poc doctor
./tools/shield-poc configure
./tools/shield-poc configure-overlay
./tools/shield-poc camera-overlay --seconds 120
```

Use hidden terminal input for the private camera and page. During that managed preview choose Settings → **Save camera** or **Update camera** and confirm on the TV. Verify a fresh private preview before pairing. Settings → **Forget camera** clears only the app’s sealed camera record. Keystore loss requires reprovisioning. There is no camera configuration write. The trusted camera and HTML legs use the local network and may be unencrypted. Keep them isolated.

The first station setup uses `./tools/stream setup` to record the two existing verified SSH names and HOME LAN address. `./tools/stream stage` builds and stages role-specific bundles and runs offline checks only. `./tools/stream link` initializes dedicated station identities and checks the two WireGuard ports. The current station is already initialized. A rejected link check does not authorize a firewall change. See the [station guide](station.md) before any network or provider operation.

On an unpaired app, `./tools/stream enroll` obtains a single-use invitation over verified SSH. The laptop compares a trusted certificate, and the TV must display the same four groups as the operator terminal. Select **Pair relay** only on a match. The device generates its own capability. LG1 stores only its verifier. An expired or rejected invitation leaves the broadcaster off. If both sides disagree afterward, revoke on LG1 first, then forget the relay on the TV and repeat pairing. A paired TV still needs a live host session and an explicit TV start.
