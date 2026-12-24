# Licensing and third-party notices

The project follows the [Lightning Goats license](../LICENSE) from the [pinned organization repository](https://github.com/lightning-goats/lightning-goats/blob/b2e2768f8350a8f5e627f6322cdd898b9e354d39/LICENSE), `LicenseRef-MITNC-1.0`. Upstream components retain their respective licenses. The app uses the operator-supplied Lightning Goats PNG unchanged. The launcher lettering uses Montserrat outlines under the [SIL Open Font License](../app/src/main/assets/licenses/MONTSERRAT-OFL.txt). Redistribution of the brand requires the appropriate rights.

| Component | Role | Applicable material |
|---|---|---|
| Gradle 8.9 wrapper | Builds the APK. The launcher looks for a checkout-local JDK and SDK. | [Distribution license](licenses/GRADLE-8.9-LICENSE.txt), [notice](licenses/GRADLE-8.9-NOTICE.txt) |
| Kotlin 2.0.21 | JVM and Android standard library | [Apache 2.0](../app/src/main/assets/licenses/APACHE-2.0-ZXING-LICENSE.txt), [JetBrains notice](../app/src/main/assets/licenses/KOTLIN-NOTICE.txt) |
| JetBrains annotations 13.0 | Kotlin dependency | [Apache 2.0](https://github.com/JetBrains/java-annotations/blob/master/LICENSE.txt) |
| WireGuard Android tunnel 1.0.20260102 | Optional direct LG1 transport, GoBackend only | [Upstream](https://git.zx2c4.com/wireguard-android/), [runtime notices](../app/src/main/assets/licenses/WIREGUARD-NOTICE.txt) |
| ZXing Core 3.5.3 | Two synthetic program QR textures | [License](../app/src/main/assets/licenses/APACHE-2.0-ZXING-LICENSE.txt), [notice](../app/src/main/assets/licenses/ZXING-NOTICE.txt) |
| JUnit 4.13.2 and JSON-java 20240303 | JVM tests only | [JUnit](https://github.com/junit-team/junit4/blob/r4.13.2/LICENSE-junit.txt), [JSON-java](https://github.com/stleary/JSON-java/blob/20240303/LICENSE) |
| Android SDK, NDK and build tools | Local toolchain installed separately by the operator | [Android SDK license](https://developer.android.com/studio#terms) |

The APK includes the project license and runtime notices in `assets/licenses/`. The native timing query calls the platform EGL implementation. No video codec library is bundled. The emergency debug build uses Maven's Android 11 API jar only at compile time.

Fedora dependencies run separately and are not in the APK. See [FFmpeg licensing](https://ffmpeg.org/legal.html), [PyAV](https://github.com/PyAV-Org/PyAV), [NumPy](https://numpy.org/doc/stable/license.html), [Pillow](https://pillow.readthedocs.io/en/stable/about.html#license), [python-qrcode](https://github.com/lincolnloop/python-qrcode) and [ZXing-C++](https://github.com/zxing-cpp/zxing-cpp). The Python wheel set, SDK, Gradle caches, debug signer and camera evidence remain outside version control.

The separate host bundles include the upstream licenses for [nostr-stream](https://github.com/lightning-goats/nostr-stream/tree/ea2095eb80aa337e62e53a9fa9efda194f841cc8), [nginx](https://nginx.org/LICENSE), [nginx-rtmp-module](https://github.com/arut/nginx-rtmp-module/tree/6c7719d0ba32e00b563ec70bd43dad11960fa9c4) and [yt-dlp](https://github.com/yt-dlp/yt-dlp/releases/tag/2026.12.12) as applicable. The adapter generator and relay build script record the modifications. These components do not ship in the Android package.
