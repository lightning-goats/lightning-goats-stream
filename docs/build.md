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

Gradle signs with the local Android debug key. Preserve it in the normal user account to keep update compatibility. A build made with another key has a different checksum and cannot update this APK in place. Do not put keys or signing settings into this checkout. The build has no production signing, service deployment or publishing step. `./gradlew assembleRelease` builds an unsigned variant for future operator review. The ADB control socket is disabled when the package is not debuggable. A release is outside this gate.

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

Before the SDK decision the first hardware proof was built with `python3 tools/open/build.py`. This path uses Maven's Android 11 framework from Robolectric as a compile-time API, Kotlin, AAPT2, D8 and apksig. It compiles a debug APK and checks its signature. It has no native timestamp probe or AGP lint and cannot replace the standard qualification build. The fallback and Gradle share a debug APK output path. After using the fallback run `./gradlew clean assembleDebug test lint` before comparing AGP builds. All hardware observations in this project come from the paired Shield.
