plugins {
    id("com.android.application")
    id("org.jetbrains.kotlin.android")
}
android {
    namespace = "org.lightninggoats.shield"
    compileSdk = 35
    defaultConfig {
        applicationId = "org.lightninggoats.shield.poc"
        minSdk = 29
        targetSdk = 35
        versionCode = 11
        versionName = "1.1-g1"
    }
    compileOptions {
        sourceCompatibility = JavaVersion.VERSION_17
        targetCompatibility = JavaVersion.VERSION_17
    }
    kotlinOptions { jvmTarget = "17" }
}
dependencies {
    implementation("androidx.media3:media3-exoplayer:1.5.1")
    implementation("androidx.media3:media3-exoplayer-rtsp:1.5.1")
    implementation("com.google.zxing:core:3.5.3")
}
