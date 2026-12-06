# Wear OS setup

## GHOST V10 APKs

The [Preview 6 release](https://github.com/prokyle123/tesla-intelligence-core/releases/tag/v2.0.0-preview.6) contains `GHOST-Wear-v0.8.0.apk` and its matching `GHOST-Companion-v0.9.7.apk`. The phone publishes timestamped snapshots and accepts refresh requests over the Wearable Data Layer. Use the same pairing and signer on both devices. Build sources are under [companion/ghost-v10](../companion/ghost-v10/). See the [V10 app setup](GHOST_V10.md#android-and-wear-os) and the [emulator gallery](SCREENSHOTS.md#ghost-v10--v2-preview6).


The signed Wear APK was installed and launched on a Wear OS emulator. Live paired delivery to a physical Galaxy Watch7 was outside the public package acceptance run.

## Wireless ADB

Use [Android Platform Tools](https://developer.android.com/tools/releases/platform-tools) and connect your computer and watch to the same Wi-Fi network. On the watch, enable Developer options, ADB debugging, and Wireless debugging. Open **Pair new device**, then run the following commands with the addresses shown on your watch.

```bash
adb pair WATCH_IP:PAIRING_PORT
adb connect WATCH_IP:CONNECTION_PORT
adb devices
adb -s WATCH_IP:CONNECTION_PORT install -r path/to/wear.apk
```

Enter the displayed code at the `adb pair` prompt. Take the connection port from the main Wireless debugging screen. Android requires the same certificate for an in-place APK update. See [Android’s Wear OS Wi-Fi debugging guide](https://developer.android.com/training/wearables/get-started/debug-wifi).

## Companion pairing

Complete the watch’s normal setup with the phone first. For emulators, use [Android Studio’s Wear OS pairing assistant](https://developer.android.com/training/wearables/get-started/connect-phone). Set up the phone’s server connection using the [GHOST V10 app guide](GHOST_V10.md#android-and-wear-os). Application-level pairing and synchronization require compatible phone and watch builds. Install the matching V10 pair before testing delivery. Use the phone?s sync status and the watch?s last-observation age to confirm a recent snapshot.
