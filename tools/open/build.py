"""Build a debug-only APK from Maven's open Android tools and Android 11 APIs."""
from pathlib import Path
import argparse
import os
import subprocess
import sys
import tempfile
import zipfile

parser = argparse.ArgumentParser()
parser.add_argument("--separate", action="store_true", help="Keep the Gradle APK intact")
options = parser.parse_args()
root = Path(__file__).resolve().parents[2]
work = root / ".private/build"
tools = work / "local"
java_bin = root / ".private/tools/jdk-17.0.21.1+2/bin"
if not java_bin.exists():
    java_bin = Path(os.environ.get("JAVA_HOME", "/usr/lib/jvm/java-17-openjdk")) / "bin"
if not (java_bin / "javac").is_file():
    sys.exit("A JDK 17 is required")
keystore = Path.home() / ".android/debug.keystore"
if not keystore.exists():
    keystore.parent.mkdir(mode=0o700, exist_ok=True)
    subprocess.run([java_bin / "keytool", "-genkeypair", "-keystore", keystore, "-alias", "androiddebugkey",
                    "-storepass", "android", "-keypass", "android", "-keyalg", "RSA", "-keysize", "2048",
                    "-validity", "10000", "-dname", "CN=Android Debug,O=Android,C=US"], check=True)
subprocess.run([root / "gradlew", "-p", root / "tools/open", "fetch", "--console", "plain"],
               cwd=root, check=True)
framework = next((tools / "framework").glob("android-all*.jar"))
libraries = [str(p) for p in (tools / "runtime").glob("*.jar")]
src = root / "app/src/main"
dest = work / "fallback/app-debug.apk" if options.separate else root / "app/build/outputs/apk/debug/app-debug.apk"
dest.parent.mkdir(exist_ok=True, parents=True)
java = [str(java_bin / "java"), "-Xmx1800m", "-cp", f"{tools}/tools/*"]


def run(args):
    subprocess.run(args, cwd=work, check=True)


def build():
    with zipfile.ZipFile(next((tools / "packaging").glob("*linux.jar"))) as archive:
        archive.extract("aapt2", work)
    (work / "aapt2").chmod(0o700)
    manifest = (src / "AndroidManifest.xml").read_text()
    manifest = manifest.replace("<manifest ", '<manifest package="org.lightninggoats.shield.poc" ')
    manifest = manifest.replace('android:name=".MainActivity"', 'android:name="org.lightninggoats.shield.MainActivity"')
    # Data extraction rules were added after the Android 11 API used by the fallback.
    manifest = manifest.replace('android:dataExtractionRules="@xml/data_extraction_rules"', '')
    manifest = manifest.replace("<application", '<application android:debuggable="true"', 1)
    (work / "AndroidManifest.xml").write_text(manifest)
    run(["./aapt2", "compile", "--dir", src / "res", "-o", "resources.zip"])
    with tempfile.TemporaryDirectory(dir=work) as temp:
        generated = Path(temp)
        run(["./aapt2", "link", "-I", framework, "--manifest", "AndroidManifest.xml", "-A", src / "assets",
             "--min-sdk-version", "29", "--target-sdk-version", "35", "--version-code", "11",
             "--java", generated, "--custom-package", "org.lightninggoats.shield",
             "--version-name", "1.1-studio", "resources.zip", "-o", "unsigned.apk"])
        run([java_bin / "javac", "-d", generated, generated / "org/lightninggoats/shield/R.java"])
        with zipfile.ZipFile(work / "resources.jar", "w") as jar:
            for entry in generated.rglob("*.class"):
                jar.write(entry, entry.relative_to(generated))
    libraries.append(str(work / "resources.jar"))
    files = sorted((src / "java").rglob("*.kt"))
    run(java + ["org.jetbrains.kotlin.cli.jvm.K2JVMCompiler", "-jvm-target", "17", "-no-stdlib",
                "-no-reflect", "-classpath", os.pathsep.join([str(framework), *libraries]),
                "-d", "compiled.jar", *files])
    run(java + ["com.android.tools.r8.D8", "--min-api", "29", "--lib", framework,
                "--output", "dex.zip", "compiled.jar", *libraries])
    with zipfile.ZipFile(work / "dex.zip") as dex, zipfile.ZipFile(work / "unsigned.apk", "a") as apk:
        for entry in dex.namelist():
            if entry.endswith(".dex"):
                apk.writestr(entry, dex.read(entry), compress_type=zipfile.ZIP_DEFLATED)
    run(java + [root / "tools/open/Sign.java", "unsigned.apk", dest])


try:
    build()
except subprocess.CalledProcessError as error:
    sys.exit(error.returncode)
