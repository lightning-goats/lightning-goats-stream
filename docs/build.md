# Fedora build and verification

The verified target is the 64-bit SHIELD TV Pro (mdarcy) on API 30. The app targets Android 35, requires API 29 or later, GLES 3 and Leanback. Its sole native object is a small ARM64 query for display timing. The standard build uses Kotlin 2.0.21, Android Gradle plugin 8.7.3, Gradle 8.9, JDK 17, platform 35, build tools 34.0.0, NDK r27c and ZXing Core 3.5.3. The wrapper checks the Gradle distribution checksum. Android unit tests use JUnit 4.13.2 and JSON-java 20240303.

## Existing checkout

On the configured Fedora laptop, from the repository root, run

```sh
./gradlew assembleDebug test lint
./tools/shield-poc doctor
.private/venv/bin/python -m unittest discover -s tests -v
./tools/shield-poc check-transport
(
    cd app/build/outputs/apk/debug
    sha256sum app-debug.apk > app-debug.apk.sha256
    sha256sum --check app-debug.apk.sha256
)
JAVA_HOME="$PWD/.private/tools/jdk-17.0.21.1+2" .private/sdk/build-tools/34.0.0/apksigner verify --verbose app/build/outputs/apk/debug/app-debug.apk
```

The package is `org.lightninggoats.shield.poc`. The installer uses `adb -s` for the authorized Shield, `install -r -t` to update only this package and an explicit Activity launch. A timed suite installs its own APK. It checks the SHA-256 of that package's installed `base.apk` against the local artifact and repeats the check before each camera trial. The random Android installation path stays out of the report. For manual sideloading first select the paired Shield with the operator's local `ANDROID_SERIAL`, then run

```sh
adb -s "$ANDROID_SERIAL" install -r -t app/build/outputs/apk/debug/app-debug.apk
adb -s "$ANDROID_SERIAL" shell am start -W -n org.lightninggoats.shield.poc/org.lightninggoats.shield.MainActivity
```

## Private Shield update

The lab build uses the local Android debug key. Preserve it outside the checkout. The private station uses that same signing identity for in-place updates. This keeps the application ID and data intact. Keep these APKs private. A public distribution would need a separate signing plan.

To stage a non-debuggable update, use the previously installed, verified APK as the certificate reference. For the v26 to v27 update the reference was the verified v26 release. To reproduce the build, run

```sh
export JAVA_HOME="$PWD/.private/tools/jdk-17.0.21.1+2"
tools/stage-private-release app/build/distributions/lightning-goats-stream-v26-private-release.apk
```

The script runs offline release assembly, unit tests and lint. It signs locally using the existing standard SDK debug keystore, verifies the signing certificate, API 30 signature, alignment, application ID and debug flag, and writes the APK and checksum under `app/build/distributions`. It never installs or publishes. Preserve the verified reference before cleaning build outputs. For future builds pass the last installed private APK.

Only update off air with explicit deployment approval. Use an in-place `adb install -r` on the selected Shield. Never uninstall for a signature mismatch. Check pairing, saved camera, HOME route and preview before starting another broadcast. The release disables the lab control socket, including enrollment and synthetic exercises. If re-enrollment is needed, plan a same-key maintenance build with an equal or higher version code. Avoid the debug installer on a production Shield.

For an already upgraded Shield and LG1, see the [update break procedure](operator.md#updating-the-shield-during-a-broadcast-v28-and-compatible-lg1).

For a coordinated short interruption on legacy versions, preload the verified APK with Android’s package installer using a package-bound replacement session. Keep the session uncommitted while live. Match the device, installed APK hash and session record again before switching. With the operator at the TV, wait for **Pause streaming** and confirm the foreground Activity reports paused and no longer streaming. Commit the session and launch the Activity together. Verify the installed base APK hash, saved camera and pairing. The operator can select **Go live… → Start broadcast** directly from standby. Provider continuity is not guaranteed.

For read-only counters with the Activity open, run

```sh
adb -s "$ANDROID_SERIAL" shell dumpsys activity org.lightninggoats.shield.poc/org.lightninggoats.shield.MainActivity | grep 'LG '
```

## New workstation

Use a private checkout on x86-64 Linux. The verification host had Fedora 45, FFmpeg and ffprobe 9.0.3 with libx264, the native AAC encoder, drawtext and testsrc2, Android platform ADB 37.0.1 and uv 0.13.14. The system Python was newer than some wheels, so the test environment uses CPython 3.13.18.

The following steps are for a **fresh** checkout. Skip downloads for equivalent existing tools. The wrapper selects `.private/tools/jdk-17.0.21.1+2` and `.private/sdk` when present. Otherwise use the normal `JAVA_HOME` and `ANDROID_HOME`.

```sh
umask 077
mkdir -p .private/tools .private/sdk/cmdline-tools
uv python install --no-bin --install-dir "$PWD/.private/tools/python" 3.13.18
uv venv --no-project --python "$PWD/.private/tools/python/cpython-3.13.18-linux-x86_64-gnu/bin/python3" .private/venv
uv pip install --python .private/venv/bin/python --only-binary :all: -r tools/requirements.txt
curl -fL 'https://github.com/adoptium/temurin17-binaries/releases/download/jdk-17.0.21.1%2B2/OpenJDK17U-jdk_x64_linux_hotspot_17.0.21.1_2.tar.gz' -o .private/tools/jdk.tar.gz
echo '0b0ac5eab6db6abaec68c9913bcddb31321e5da411c45073d520d9c125e6f7b4  .private/tools/jdk.tar.gz' | sha256sum -c -
tar -xzf .private/tools/jdk.tar.gz -C .private/tools
export JAVA_HOME="$PWD/.private/tools/jdk-17.0.21.1+2"
curl -fL 'https://dl.google.com/android/repository/commandlinetools-linux-13114758_latest.zip' -o .private/tools/commandline.zip
echo '7ec965280a073311c339e571cd5de778b9975026cfcbe79f2b1cdcb1e15317ee  .private/tools/commandline.zip' | sha256sum -c -
unzip -q .private/tools/commandline.zip -d .private/sdk/cmdline-tools
mv .private/sdk/cmdline-tools/cmdline-tools .private/sdk/cmdline-tools/latest
```

Review the [Android SDK terms](https://developer.android.com/studio#terms) as the operator. Only install under accepted terms. The local SDK manager handles its own license prompt.

```sh
.private/sdk/cmdline-tools/latest/bin/sdkmanager --sdk_root="$PWD/.private/sdk" 'platforms;android-35' 'build-tools;34.0.0' 'ndk;27.2.12479018' platform-tools
```

Run the existing checkout commands above. The Gradle wrapper JAR SHA-256 is `498495120a03b9a6ab5d155f5de3c8f0d986a449153702fb80fc80e134484f17`. The only wrapper script change selects the private toolchain if provisioned. First-run artifact downloads use Google's Maven repository, Maven Central and the Gradle distribution site. The SDK platform tools reside under the private SDK. The harness uses the established `adb` on PATH and leaves the operator's ADB server alone.

## Diagnostic fallback

Run `python3 tools/open/build.py --separate` to build a diagnostic APK at `.private/build/fallback/app-debug.apk` without replacing the Gradle output. This path uses Maven’s Android 11 framework from Robolectric as a compile-time API, Kotlin, AAPT2, D8 and apksig. It verifies the signature but lacks the native timestamp probe and AGP lint. The historical invocation without the flag writes to the same path as Gradle. Rebuild with `./gradlew clean assembleDebug test lint` afterward. All hardware observations come from the paired Shield.
