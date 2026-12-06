# GHOST phone and Wear OS

This Gradle project builds the 0.9.7 companion and the 0.8.0 Wear application. Both use the same package identifier and must use the same signing certificate for Data Layer delivery. The checkout does not include signing keys.

Use JDK 17, Android SDK 35, NDK 27.2.12479018 and CMake 3.22.1. Build and test from the repository root with:

```sh
bash companion/ghost-v10/gradlew -p companion/ghost-v10 :phone-companion:testDebugUnitTest :phone-companion:assembleRelease :wear-app:assembleRelease
```

For release signing, use your existing private key. For local development, use debug tasks and matching debug keys on the two devices. Read the [V10 operator guide](../../docs/GHOST_V10.md), [Wear OS help](../../docs/WEAR_OS.md), and [third-party notices](../../docs/THIRD_PARTY_NOTICES.md).
