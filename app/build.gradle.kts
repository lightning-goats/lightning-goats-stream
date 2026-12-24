plugins {
    id("com.android.application")
    id("org.jetbrains.kotlin.android")
}
android {
    namespace = "org.lightninggoats.shield"
    compileSdk = 35
    ndkVersion = "27.2.12479018"
    externalNativeBuild {
        ndkBuild { path = file("src/main/jni/Android.mk") }
    }
    packaging.jniLibs.excludes += setOf("**/libwg.so", "**/libwg-quick.so")
    defaultConfig {
        applicationId = "org.lightninggoats.shield.poc"
        minSdk = 29
        targetSdk = 35
        versionCode = 13
        versionName = "1.1-studio"
        ndk { abiFilters += "arm64-v8a" }
    }
    compileOptions {
        sourceCompatibility = JavaVersion.VERSION_17
        targetCompatibility = JavaVersion.VERSION_17
    }
    kotlinOptions { jvmTarget = "17" }
}
dependencies {
    implementation("com.wireguard.android:tunnel:1.0.20260102")
    implementation("com.google.zxing:core:3.5.3")
    testImplementation("junit:junit:4.13.2")
    testImplementation("org.json:json:20240303")
}
