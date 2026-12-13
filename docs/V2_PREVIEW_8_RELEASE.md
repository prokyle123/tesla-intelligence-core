# GHOST 2.0 Preview 8

**Experimental research preview.** GitHub's Latest label identifies the primary public distribution. Independent physical ARM64 installer qualification, Preview 8 mobile and HTP qualification, phone-to-watch delivery and physical TITAN X verification remain open. The [qualified ARM64 standalone Core](https://github.com/prokyle123/tesla-intelligence-core/releases/tag/ghost-core-v0.8.28.5) remains available.

The owner confirms that the already deployed Android phone continues processing GHOST research jobs. This confirms operation of that deployment. Independent qualification of the Preview 8 debug APK is a separate milestone.

Preview 8 brings the deployed `measured-only-v3.0` engine to the public Winter Readiness dashboard. Right Now uses measured battery charge, pack temperature and present vehicle conditions. Next Departure applies the same scoring kernel to projected charge and pack temperature. Both use nonlinear credit curves, critical-condition ceilings and separate histories for the new scoring version.

The readiness score is an engineering index. It provides no vehicle safety certification or driving-range guarantee. Mathematical tests exercise the curves and deductions. Empirical calibration against real driving outcomes remains incomplete.

The source includes the native Android and Wear OS companions, optional desktop research code, and the GENESIS and EDGE research implementations. The Pi owns local telemetry, forecasts and research evidence. Researchers can enroll workers separately. Mobile research requires a configured private network path and a compatible accelerator for HTP work.

The Android and Wear OS APKs use matching debug certificates. Use a test device or emulator and consult the [mobile guide](GHOST_V10.md#android-and-wear-os) for signing compatibility. Physical ARM64 installer qualification, phone-to-watch delivery, the new mobile accelerator paths and the physical TITAN X campaign remain open. The Windows RTX build uses an independently acquired CUDA PyTorch wheel.

Use Preview 8 on a separate test installation. The standalone release remains available for Raspberry Pi OS or Debian Trixie on ARM64. See [installation and recovery](INSTALL.md), [compatibility](COMPATIBILITY.md), and [wearable setup](WEAR_OS.md).

## Download integrity

The preview bootstrap verifies the Ed25519 signature on `SHA256SUMS` with its built-in public key. It then verifies the selected archive and rejects archive links and unexpected paths. The preview key fingerprint is `cdd9b73437cfdb5bd3187e7faee0b175f1dc81180b85dde5a5544e7c18955c48` (SHA-256 of DER).
