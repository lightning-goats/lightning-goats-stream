# Lightning Goats Shield · G1 work log

**Gate in progress.** Revision 1.1 qualification uses the operator's SHIELD TV Pro, Fedora fixture and isolated receiver. No production services, remote servers, camera settings or public routes are involved. No cutover is authorized.

## Evidence index

- Device reported NVIDIA SHIELD Android TV, mdarcy, Android 11 (API 30), incremental build `7825230_4387.0822`, 64-bit process, 3,089,108,992 bytes shared RAM. Wi-Fi, 1920×1080 at 59.94 Hz. No wall meter or 4K display in this test.
- First receiver proof under `evidence/20261222-085247-smoke`. Fedora decoded 694 AVC frames and 993 AAC access units. Both synthetic codes were readable. No marker or packet mismatches. Updated simultaneous startup and timing under `evidence/reference-smoke`.
- ADB reverse diagnostic under `evidence/20261222T160210Z-baseline`. Tested debug APK SHA-256 `895ddd697820cfb6708fa106f85e9762f112168d71bb1fe1a91372ffc5a8de6d`. The operator verified visible, moving TV output including the local strip. First five minutes failed the preview-freeze check. Do not use this build for qualification.
- The initial 30-minute fixture run decoded 54,261 AVC frames and 77,956 AAC units including warm-up, with zero marker leaks or packet errors. A measured 29.974 fps on arrival and 0.0815% missed slots. A 582 ms display gap and 547 ms peak skew failed the limits. B-preview completed with zero missed slots. B-encode stopped on Activity exit after 304 seconds, before its required ten minutes.
- The updated build adds an ARM64 display timing query, a post-latch program stamp, a persistent encoder EGL surface, RTSP early-packet handling and a time-limited foreground upload only for the supervised synthetic encode-only trial. Recorded input replay reduced accumulated lead from 84.83 ms to 0.52 ms. Replay cannot substitute for a hardware retest.
- User-local Android 35, build tools 34.0.0 and NDK r27c installed under the accepted Android SDK terms. Fourteen Android unit tests in both variants and 27 host tests pass. Lint has no errors and reports the deliberately absent ChromeOS x86_64 ABI. See [the reference suite limitations](references.md).

## Next command

After the active collection exits, the next hardware checks are `./tools/shield-poc check-controls` and `./tools/shield-poc check-mux`. Direct LAN inbound traffic requires local Fedora authentication through `./tools/shield-poc lan-access`. Stop at the G1 decision.

## Rollback

Use Stop on the TV, or interrupt the test harness once and wait for cleanup. The harness closes its own RTSP and RTMP sockets and device-scoped ADB mappings. Per-trial temporary rules expire at the trial duration plus warm-up and 120 seconds. For operator-local access, `./tools/shield-poc lan-access --close` removes only the two matching entries it added. Automatic expiry is three hours. The app starts idle with publishing disarmed and stores no camera credentials. To remove only this test package, use `adb -s "$ANDROID_SERIAL" uninstall org.lightninggoats.shield.poc` after selecting the paired Shield. Preserve the private local profile and debug signing key for future runs. There are no server-side changes to revert.
