plugins {
    id("com.android.application")
    id("org.jetbrains.kotlin.android")
    id("org.jetbrains.kotlin.plugin.compose")
}
android {
    namespace = "com.ghost.winter.wear"
    compileSdk = 35
    defaultConfig {
        minSdk = 30
        applicationId = "com.ghost.winter"; targetSdk = 34; versionCode = 12; versionName = "0.10.0-proactive"
    }
    compileOptions { sourceCompatibility = JavaVersion.VERSION_17; targetCompatibility = JavaVersion.VERSION_17 }
    kotlinOptions { jvmTarget = "17" }
    buildFeatures { compose = true }
}
dependencies {
    implementation("androidx.concurrent:concurrent-futures:1.2.0")
    implementation("androidx.wear.tiles:tiles:1.4.1")
    implementation("androidx.wear.protolayout:protolayout:1.2.1")
    implementation("androidx.wear.watchface:watchface-complications-data-source-ktx:1.2.1")
    implementation("androidx.wear:wear:1.3.0")

    implementation(project(":shared-data"))
    implementation("androidx.compose.animation:animation-core:1.7.5")
    implementation("androidx.work:work-runtime-ktx:2.9.1")
    implementation("com.google.android.gms:play-services-wearable:19.0.0")

    implementation("androidx.activity:activity-compose:1.9.3"); implementation("androidx.wear.compose:compose-material:1.4.1"); implementation("androidx.compose.foundation:foundation:1.7.5"); implementation("androidx.compose.ui:ui:1.7.5")

}
