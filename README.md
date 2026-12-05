# Tesla Intelligence Core

Tesla Intelligence Core is a self-hosted Tesla telemetry, forecasting, and computational research platform. It runs on a Raspberry Pi, keeps vehicle history local, and uses that history to forecast pack temperature, charging progress, and next-departure readiness.

**V2 preview.5 release source** · Research Lab V7.1 · [Releases](https://github.com/prokyle123/tesla-intelligence-core/releases)

![Winter Readiness dashboard running with synthetic telemetry](docs/images/v2-candidate/winter-readiness.webp)

## What it does

| Capability | What you can see |
| --- | --- |
| Winter Readiness | Current conditions, projected departure SOC and pack temperature, score availability, and the limiting factors |
| Thermal and charging forecasts | Battery-pack temperature, charging progress, and Level 1 power limits, with evidence and uncertainty where supported |
| Neural forecasting and continuous learning | Forecasts learned from local observations and historical reconciliation, plus outcome tracking and model comparisons |
| Research Lab | Shadow particle experiments, computation receipts, ensemble inversion, and optional Linux GPU worker enrollment |
| Android companion | The dashboard, connection status, and optional background notifications from your own core installation |

The Pi handles telemetry, history, inference, and dashboard serving on its own. The desktop worker is optional and submits research results through a restricted SSH exchange. Research candidates stay in shadow evaluation until they meet separate approval requirements. The project uses read-only telemetry.

## Install

Use a **64-bit systemd host** running Debian or Raspberry Pi OS. Raspberry Pi 5 is the reference deployment. Linux x86-64 hosts can run the core and an ordinary CPU is enough for core operation. A TeslaMate MQTT broker provides live telemetry. Tessie provides live telemetry and historical reconciliation with account and endpoint access.

To install the [preview release](https://github.com/prokyle123/tesla-intelligence-core/releases/tag/v2.0.0-preview.5), run this from a sudo-enabled account in an interactive terminal.

```bash
installer=$(curl -fsSL https://github.com/prokyle123/tesla-intelligence-core/releases/download/v2.0.0-preview.5/install-ghost.sh) && bash -c "$installer" install-ghost.sh
```

The installer verifies the release archive against its SHA-256 manifest and guides you through telemetry and vehicle setup. It starts the dashboard at `http://127.0.0.1:8766`. See the [installation and operations guide](docs/INSTALL.md) for manual setup, unattended installation, networking, optional GPU pairing, upgrades, backup, recovery, and uninstall.

## Phone and watch

The [Android companion guide](companion/android/README.md) covers configuration and building. Use a route to your own installation over a trusted private network or an authenticated HTTPS reverse proxy. The preview workflow builds the [Android 0.9.6 development APK](https://github.com/prokyle123/tesla-intelligence-core/releases/download/v2.0.0-preview.5/Tesla-Intelligence-Core-Companion-v0.9.6-debug.apk). Updating an installed APK requires a matching signing certificate.

<img src="docs/images/companion/companion-v0.9.6-home.webp" width="280" alt="Android companion 0.9.6 displaying Winter Readiness with synthetic telemetry">

Wear OS source, pairing, and a Galaxy Watch7 APK are pending verification. See [wireless ADB setup](docs/WEAR_OS.md) for a development watch.

## Dashboard gallery

These are browser captures of the running preview with synthetic telemetry. The research capture includes an actual CPU experiment on synthetic trajectories.

[Dashboard](docs/images/v2-candidate/dashboard.webp) · [Departure forecast](docs/images/v2-candidate/departure-readiness.webp) · [Unavailable departure](docs/images/v2-candidate/departure-unavailable.webp) · [Neural forecasting](docs/images/v2-candidate/neural-forecasting.webp) · [Prediction Truth Lab](docs/images/v2-candidate/validation.webp) · [Research Lab](docs/images/v2-candidate/research-lab.webp) · [Full gallery](docs/SCREENSHOTS.md)

## Maturity and privacy

A sleeping vehicle, stale telemetry, recent driving, or incomplete departure evidence can leave the score unavailable. Forecasts are advisory. Model performance depends on observation quality and local history. The V7.1 worker and research screens are preview features. The newer custom V8 production research stack remains outside this distribution.

Keep your data directory and credentials private. The dashboard binds to loopback by default. Optional weather requests share coordinates with Open-Meteo. Optional remote language-model inference receives the supplied briefing evidence.

[Architecture](docs/ARCHITECTURE.md) · [Release notes](docs/V2_RELEASE_NOTES.md) · [Changelog](CHANGELOG.md) · [Troubleshooting](docs/TROUBLESHOOTING.md) · [Privacy](PRIVACY.md) · [Security](SECURITY.md) · [MIT license](LICENSE) · [Third-party notices](docs/THIRD_PARTY_NOTICES.md)
