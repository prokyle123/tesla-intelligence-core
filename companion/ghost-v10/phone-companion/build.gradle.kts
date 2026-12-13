plugins {
    id("com.android.application")
    id("org.jetbrains.kotlin.android")

}
val edgeQnnProbe = providers.gradleProperty("edgeQnnProbe").isPresent
android {
    namespace = "com.ghost.winter.phone"
    compileSdk = 35
    ndkVersion = "27.2.12479018"
    defaultConfig {
        minSdk = 26
        applicationId = "com.ghost.winter"; targetSdk = 34; versionCode = 29; versionName = "0.10.5-proactive"
        ndk { abiFilters += listOf("arm64-v8a", "armeabi-v7a", "x86", "x86_64") }
        if (edgeQnnProbe) testInstrumentationRunner = "com.ghost.winter.phone.EdgeQnnProbe"
    }
    if (edgeQnnProbe) sourceSets.getByName("androidTest").apply {
        java.srcDir("src/qnnProbe/java")
        assets.srcDir(layout.buildDirectory.dir("edge-qnn-probe"))
        manifest.srcFile("src/qnnProbe/AndroidManifest.xml")
    }
    packaging {
        jniLibs.useLegacyPackaging = true
    }
    if (edgeQnnProbe) {
        sourceSets.getByName("debug").manifest.srcFile("src/qnnProbe/AndroidManifest.xml")
    }
    externalNativeBuild {
        cmake {
            path = file("src/main/cpp/CMakeLists.txt")
            version = "3.22.1"
        }
    }
    compileOptions { sourceCompatibility = JavaVersion.VERSION_17; targetCompatibility = JavaVersion.VERSION_17 }
    kotlinOptions { jvmTarget = "17" }

}
dependencies {
    implementation(project(":shared-data"))
    implementation("com.google.android.gms:play-services-wearable:19.0.0")
    implementation("androidx.work:work-runtime-ktx:2.9.1")
    implementation("com.google.ai.edge.litert:litert:1.4.1")
    implementation("com.qualcomm.qti:qnn-runtime:2.34.0")
    implementation("com.qualcomm.qti:qnn-litert-delegate:2.34.0")
    testImplementation("junit:junit:4.13.2")


}

// GHOST specialist JVM test runtime (not packaged in APK)
dependencies {
    testImplementation("org.json:json:20240303")
}
