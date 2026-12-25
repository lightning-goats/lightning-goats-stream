# Lightning Goats Stream on Android TV

Open **Apps → Lightning Goats Stream** using the orange goat icon. The [banner](../evidence/20261222T230811Z-tv/banner.png) and [adaptive icon](../evidence/20261222T230811Z-tv/icon.png) were rendered by the installed app. Android TV discovers the app through its [Leanback launcher entry](https://developer.android.com/training/tv/get-started/create). Adding it to the home favorites row is optional. No launcher preferences are changed during installation.

## Everyday operation

- **Watch privately.** Select **Camera preview**. Check that the camera is moving, the HTML page is current, and both receiving codes appear when enabled. The picture uses camera track 12 at 1920×1080 and the approved HTML page. The ticker and video use the same 30 Hz target. The camera must be online. No encoder or provider connection is needed to watch.
- **Hear the camera.** Press OK to open controls. Choose **Unmute TV**. The TV starts muted for each fresh preview. Local mute never mutes the stream. The broadcast uses the actual camera microphone, converted from 16 kHz mono to AAC-LC 44.1 kHz stereo. The TV remote microphone is never used.
- **Start intentionally.** Check that nobody else is publishing, that the paired relay is ready for the correct providers, and that the test or live permissions cover the camera, audio, Nostr activity and cost. From preview press OK, then Left from **Stop preview** to **Go live…**. Verify the destination names, audio, notes policy and any plaintext warning. The initial choice is Cancel. Select **Start broadcast** only if all match. Back closes the control panel. A status receipt indicates delivery to the relay. Confirm viewer playback independently.
- **Pause output.** Press Play/Pause, or OK and **Pause streaming**. This cuts the network publishers, leaves the camera and HTML moving, and retains the TV sound setting. A detached preview is reattached. The providers can end a broadcast when input stops. A subsequent session can get a new YouTube ID. The interruption does not send a frozen frame or a holding slate.
- **Resume.** Choose **Resume…** or press Play/Pause again. Recheck destinations, then confirm. There is no daily timer. If the relay restarts, recheck the picture and confirm a fresh start.
- **Stop and leave.** **Stop broadcast** releases the camera too. To leave, select **Exit**, or press Back through settings and controls until the activity closes. While live, confirm **Stop and exit**. Otherwise the first Back on a clean preview returns to Android TV. A new launch is off air. The [Android TV navigation conventions](https://developer.android.com/training/tv/get-started/navigation) underpin the focus and Back handling.
- **Hold.** Settings → **Hold broadcasts** saves a local hold and pauses any real broadcast. Verify the hold before leaving the TV. **Release hold** permits manual confirmation again. It never starts a broadcast by itself.

## Updating the Shield during a broadcast (v28 and compatible LG1)

For the first upgrade from v27, finish the broadcast normally and upgrade both
components off air. The following procedure applies to subsequent Shield updates.
LG1 itself must remain running throughout.

1. Prepare and verify the replacement APK before interrupting the camera.
2. With both destinations live, press OK → **Settings → Update break**.
   If this option is missing, leave the stream running and defer the update.
   Confirm **Start update break** only when ready. The TV countdown is an
   estimate. Check that LG1 reports a fresh publisher and `reconnecting` in
   `./tools/stream status` before committing the update.
3. Install the verified replacement in place, reopen Lightning Goats Stream
   and choose **Go live… → Start broadcast**. If skipping installation, choose
   **Resume…** and confirm instead. Allow time for the camera to connect and
   the first keyframe to reach LG1 within the 60 seconds.
4. Check that LG1 has cleared `reconnecting`, confirm motion and sound at
   both providers, and check HOME's announcement and goal state.

An update break sends a labeled, video-only screen without camera footage or
payment graphics. Provider costs can continue. Closing the app during this
break leaves the slate on air until recovery or timeout. An unexpected loss of
the Shield transport triggers the same bounded protection once LG1 detects it.
An already running sender can retry automatically. Relaunching the app still
requires a physical start. A lost network connection can also prevent an
intentional stop command from reaching LG1. Verify offline status before leaving.

**Pause streaming**, **Stop broadcast** and **Stop and exit** during normal
transmission request an immediate end. Use those to finish the day.
A brief camera-only outage is handled separately by the Shield for up to ten
seconds with the last picture labeled and payment graphics hidden.

## Turning off the TV

**Turning off the television can leave camera video and audio live.** To end a broadcast use **Stop broadcast** or **Stop and exit**, then verify both destinations are offline.

1. On SHIELD TV Pro open **Settings → Device Preferences → Display & Sound → Power control**. Turn off **Sleep SHIELD → When TV powers off**. The similarly named input-change switch is separate. This device-wide setting also keeps the Shield awake when you turn off the TV outside the app.
2. Confirm the broadcast on the TV and verify delivery before turning off the panel with the television's own remote. Keep the Shield powered. Avoid switching inputs, using Home or opening another app.
3. Turn the TV back on to see the preview. If Android put the display to sleep, local sound resumes muted. Use **Unmute TV** if desired. Check relay status before assuming a stopped session needs a new start.

Only a confirmed relay upload gets a foreground service, a Stop notification and a renewable partial CPU wake lock. Normal sleep detaches the TV surface and leaves the camera, HTML, encoder and upload running. Pause, Stop and termination release the service. A private preview or paused session stops on Android sleep. Process death, loss of power, force-stop and reboot cannot resume a stream automatically. No OBS laptop is needed.

This is supervised operation on Android 11. The [Android foreground upload rules](https://developer.android.com/develop/background-work/services/fgs/service-types) and [Android 15 timeout](https://developer.android.com/develop/background-work/services/fgs/timeout) limit portability. Full-day endurance and actual system suspension remain unqualified.

## Before going live

1. **Verify exclusivity.** Make sure there is no existing YouTube or zap.stream broadcast or competing recovery process. Never stop or reconfigure another production service to make a test fit. Confirm the intended YouTube broadcast, visibility, ingest key, and start and stop behavior in [YouTube Live Control Room](https://support.google.com/youtube/answer/2907883?hl=en). A first test can reach real viewers. An unlisted stream can still be linked publicly by a watcher.
2. **Check the plan.** Confirm the intended zap.stream account and available credit. Basic can be billable. No balance top-up is implemented. The selected [YouTube RTMPS](https://developers.google.com/youtube/data/live/guides/rtmps-ingestion) route is TLS protected. If zap.stream advertises only RTMP, its final provider hop exposes the ingest key and media on the network. The operator approved the advertised Basic route for this station. Keep provider keys off the Shield.
3. **Verify the preview.** Close the panel with Back. Confirm that you see the camera and real page alone. Use Settings to check rates, missed slots, HTML updates and video bitrate. A frozen camera, missing HTML, stale receiving codes or a wrong scene is a reason to stay off air. A late page can briefly be absent at startup.
4. **Confirm the route.** Shield opens one authenticated, certificate-pinned TLS connection to LG1 using [direct WireGuard or the HOME pass-through](station.md#direct-lg1-and-home-fallback). LG1 runs a separate unprivileged nginx prefix and two independent outbound workers. No SSH forwarding is used. HOME checks LG1 over a separate mutually authenticated WireGuard socket. The laptop is optional for status and independent verification. Use the remote for daily operation.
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
