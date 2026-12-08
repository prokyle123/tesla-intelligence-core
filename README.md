<div align="center">

# Tesla Intelligence Core

### Local Tesla forecasting, Winter Readiness, and a distributed scientific research lab

**[V2.0.0 Preview 6 · GHOST V10](https://github.com/prokyle123/tesla-intelligence-core/releases/tag/v2.0.0-preview.6)**

A Raspberry Pi owns your vehicle history, forecasts, and evidence. An optional desktop GPU and Android phone investigate where those forecasts can improve. The phone and Wear OS watch bring the same Core data with you.

[Install GHOST](#install-ghost-core-08285) · [Preview install](#one-command-install) · [See it running](#screens-from-the-running-system) · [Phone and watch](#phone-and-watch) · [How it works](#architecture) · [Download the preview](https://github.com/prokyle123/tesla-intelligence-core/releases/tag/v2.0.0-preview.6)

[![GHOST V10 preview](https://img.shields.io/badge/preview-v2.0.0--preview.6-845ef7)](https://github.com/prokyle123/tesla-intelligence-core/releases/tag/v2.0.0-preview.6)
[![Stable release](https://img.shields.io/github/v/release/prokyle123/tesla-intelligence-core)](https://github.com/prokyle123/tesla-intelligence-core/releases)
[![Smoke tests](https://github.com/prokyle123/tesla-intelligence-core/actions/workflows/smoke.yml/badge.svg)](https://github.com/prokyle123/tesla-intelligence-core/actions/workflows/smoke.yml)
[![MIT license](https://img.shields.io/badge/license-MIT-32b88a)](LICENSE)
![Raspberry Pi](https://img.shields.io/badge/Raspberry_Pi-reference_host-c51a4a?logo=raspberrypi)
![NVIDIA CUDA](https://img.shields.io/badge/NVIDIA-CUDA-76b900?logo=nvidia)
![Android](https://img.shields.io/badge/Android-companion-3ddc84?logo=android)
![Wear OS](https://img.shields.io/badge/Wear_OS-watch-4285f4)

![Python](https://img.shields.io/badge/Python-core-3776ab?logo=python&logoColor=white)
![Kotlin](https://img.shields.io/badge/Kotlin-mobile-7f52ff?logo=kotlin)
![Web](https://img.shields.io/badge/JavaScript_%2F_HTML_%2F_CSS-web-f7df1e)
![SQLite](https://img.shields.io/badge/SQLite-local_history-003b57?logo=sqlite)
![Bash](https://img.shields.io/badge/Bash-guided_install-4eaa25?logo=gnubash)
![systemd](https://img.shields.io/badge/systemd-services_and_timers-5865f2)

</div>

## GHOST Intelligence — December reference-system update

> The newest reference deployment includes continuous thermal recovery and expanded distributed research. These additions are under consolidated release review; the published installers above and below retain their existing versions.

| **Predict** | **Investigate** | **Verify** |
| :--- | :--- | :--- |
| Local Winter Readiness, temperature trajectories and departure context | Pi-coordinated GPU and phone neural experiments | Independent numerical receipts, chronological evidence and shadow comparisons |

### From telemetry to scientific discovery

```mermaid
flowchart LR
    A["Measured vehicle history"] --> B["Pi production forecast"]
    A --> C["GENESIS research planner"]
    C --> D["Desktop CUDA"]
    C --> E["Phone CPU / GPU / HTP"]
    D --> F["Pi numerical verification"]
    E --> F
    F --> G["Scientific memory"]
    G --> C
    G --> H["Independent shadow evaluation"]
    H --> I["Separate authorized promotion"]
```

**New reference-deployment work:** qualified immediate parked forecasting after driving, measured thermal recovery, bounded neural candidate expansion, matched desktop cohort exploration, capability-aware dispatch and continued scientific memory. Independent evidence requirements remain in place; no automatic promotion of new research candidates is enabled. The Pi remains the authoritative standalone Core.

### Engineering scale

| Measured review snapshot | Count |
| --- | ---: |
| Collected live Pi, GENESIS and mobile source-extension files | 342 |
| Physical source lines (including blanks/comments) | 137,076 |
| Nonblank source lines | 123,119 |
| Python files passing syntax parsing | 235 |
| Reviewed file checksums matching | 967 / 967 |

These counts are from the December 7 private reference-source review, excluding previous release staging and tooling. They are not unique authored logical lines; staged variants and embedded markup may inflate the count. Syntax and checksum checks are not a clean-install certification.

### Updated manuals

| [User and operator manual](docs/GHOST_V2_USER_MANUAL.md) | [Developer and scientific reference](docs/GHOST_V2_DEVELOPER_MANUAL.md) |
| --- | --- |
| Installation walkthrough, daily use, research, phone/watch, privacy and troubleshooting | Source statistics, algorithms, scheduler architecture, accelerator evidence, validation and release gates |

The consolidated V2 stable installer is pending independent clean-install, upgrade, rollback and hardware acceptance. Continue using the existing published Core or explicitly labeled preview until those checks pass.

## December 2026 research candidate (Preview 7)

This branch is a development candidate combining selected December live-core updates, expanded EDGE/TITAN research, GENESIS source and mobile source with the existing portable installer. It does **not** replace the signed stable Core. The new release is not qualified for production upgrades. See [release notes](docs/V2_PREVIEW_7_RELEASE.md). Existing signed mobile APKs remain on Preview 6.

## Install GHOST Core 0.8.28.5

[![Install GHOST Core 0.8.28.5](https://img.shields.io/badge/Install-GHOST_Core_0.8.28.5-1f883d?style=for-the-badge)](https://github.com/prokyle123/tesla-intelligence-core/releases/download/ghost-core-v0.8.28.5/install-ghost-core.sh)

Use a Raspberry Pi 5 with 64-bit Raspberry Pi OS Trixie or Debian 13 arm64. The installer needs systemd, Python 3.13 from APT, sudo, curl, 4 GB of installed RAM, 512 MiB of available RAM and 4 GiB of free storage.

```bash
d=$(mktemp -d) && curl -q -fsSL --proto '=https' --proto-redir '=https' https://github.com/prokyle123/tesla-intelligence-core/releases/download/ghost-core-v0.8.28.5/install-ghost-core.sh -o "$d/install-ghost-core.sh" && bash "$d/install-ghost-core.sh"
```

Open **http://127.0.0.1:8766/** on the installation or forward the port through SSH. Connect your own Tessie account during setup or continue in local mode. HIVE is optional and requires explicit consent and a compatible HTTPS coordinator.

[Release and archive](https://github.com/prokyle123/tesla-intelligence-core/releases/tag/ghost-core-v0.8.28.5) · [Installation, rollback and uninstall](https://github.com/prokyle123/tesla-intelligence-core/releases/download/ghost-core-v0.8.28.5/INSTALL.md) · [SHA-256 checksums](https://github.com/prokyle123/tesla-intelligence-core/releases/download/ghost-core-v0.8.28.5/SHA256SUMS) · [Ed25519 signature](https://github.com/prokyle123/tesla-intelligence-core/releases/download/ghost-core-v0.8.28.5/SHA256SUMS.sig) · [Public key](https://github.com/prokyle123/tesla-intelligence-core/releases/download/ghost-core-v0.8.28.5/ghost-core-release-key.pem) · [Version manifest](https://github.com/prokyle123/tesla-intelligence-core/releases/download/ghost-core-v0.8.28.5/release-manifest.json)

Ed25519 key fingerprint (SHA-256 of DER), `0258b257c495cbcd30abb0212af9de343f87922114741ae665141300012b722b`.

<details>
<summary>Dashboard and Research Lab screenshots from a clean installation</summary>

![Private GHOST Core dashboard in local mode](docs/images/ghost-core-0.8.28.5/ghost-core-dashboard.png)
![GHOST Core Research Lab in local mode](docs/images/ghost-core-0.8.28.5/ghost-core-research.png)

</details>


![Live Winter Readiness dashboard running on the reference Pi](docs/images/v10/winter-readiness.webp)

## One-command install

On a **64-bit Debian or Raspberry Pi OS systemd host**, open an interactive terminal from a sudo-enabled account. Have a read-only Tessie token or access to a TeslaMate MQTT broker ready.

```bash
installer=$(curl -fsSL https://github.com/prokyle123/tesla-intelligence-core/releases/download/v2.0.0-preview.6/install-ghost.sh) && bash -c "$installer" install-ghost.sh
```

The launcher downloads a versioned archive, checks its SHA-256 checksum, and starts the guided installer. Setup validates source access, discovers available vehicles, writes private configuration, installs services, and checks the dashboard. Open **http://127.0.0.1:8766/** on the host or use the private access options in the install guide.

| Next step | Guide |
| --- | --- |
| Set up telemetry, choose a vehicle, or deploy unattended | [Install and operations](docs/INSTALL.md) |
| Reach the Core from a phone or another computer | [Private remote access](docs/REMOTE_ACCESS.md) |
| Enable the V10 EDGE coordinator or an optional worker | [GHOST V10 setup](docs/GHOST_V10.md#enable-edge) |
| Upgrade an existing installation or roll back | [Upgrade and recovery](docs/INSTALL.md) |
| Inspect or download every release artifact | [Preview 6 release](https://github.com/prokyle123/tesla-intelligence-core/releases/tag/v2.0.0-preview.6) |

## What it does

After an overnight cold soak, a plugged-in Tesla can still have a cold battery and limited usable charging power. Tesla Intelligence Core combines observed pack temperature, charging input, weather, and learned departure context to answer a more useful question than “is it plugged in?” **What conditions should I expect when I leave, and how confident is the forecast?**

| Surface | What you can use it for |
| --- | --- |
| **Winter Readiness** | See pack and cabin conditions, charge progress, departure estimates, limits, and evidence availability. |
| **Prediction audits** | Compare issued forecasts to later observations by model, horizon, and operating regime. |
| **Research Lab** | Inspect historical replays, thermal experiments, candidate evaluations, and desktop compute receipts. |
| **EDGE Research Lab** | Follow worker leases, mobile compute, accelerator qualification, research opportunities, and independent result verification. |
| **Android companion** | Connect to your Core, publish snapshots to the watch, track local forecast accuracy, and opt into mobile research. |
| **Wear OS** | Read recent readiness, charging, and forecast information on the watch, with tile and compatible voice features. |

The Core continues collecting telemetry, forecasting, and serving dashboards when the desktop, phone, or watch is offline. Missing measurements and insufficient history can leave a forecast or readiness score unavailable.

## Screens from the running system

These web and phone captures show the deployed reference system. Identifying details have been masked. Watch captures are labeled separately in the [gallery](docs/SCREENSHOTS.md).

| TITAN Research Lab | EDGE Research Lab |
| --- | --- |
| ![TITAN research dashboard showing desktop research activity](docs/images/v10/titan-research.webp) | ![EDGE research coordinator showing the distributed worker network](docs/images/v10/edge-network.webp) |
| Native thermal jobs, compute receipts, and verification on the Pi | Research queues, workers, telemetry, and scientific governance |

| Accelerator evidence | Cross-domain planning |
| --- | --- |
| ![EDGE accelerator case and throughput table](docs/images/v10/edge-accelerators.webp) | ![V10 research opportunity registry and compute-time backlog](docs/images/v10/intelligence-opportunities.webp) |
| Physical Adreno and Hexagon execution, accuracy, and cache measurements | Forecast-model cohorts, supported domains, and the reason a study is waiting |

## Architecture

```mermaid
flowchart LR
    T["Tessie API and history"] --> P
    M["TeslaMate MQTT"] --> P
    W["Optional weather"] --> P
    P["Pi / Core
Ingest, reconcile, store"] --> S[("SQLite observation and model history")]
    S --> F["Forecasts, readiness, audit"]
    F --> UI["Winter Readiness and Research Lab"]
    F --> C["Android companion"]
    C --> O["Wear OS via Data Layer"]
    S --> R["Pi research planner and verifier"]
    R <-->|"Research work and receipts"| D["Optional Linux desktop
CPU / CUDA"]
    R <-->|"Research work and receipts"| E["Optional Android EDGE worker
ARM / Adreno / Hexagon"]
```

### Read-only data and local history

- **Tessie** supports live observations and eligible historical backfill. Provenance, observation time, and provider overlap matter when evidence is reconciled.
- **TeslaMate MQTT** supplies live telemetry from an existing broker. Availability varies with the broker's topics and the vehicle's state.
- **SQLite** stores history, model generations, audit outcomes, and research state locally. The release contains source, not anyone's live database or model artifacts.
- **Optional weather and narration** have separate configuration. Weather requests may send coordinates to the configured provider. A remote language-model provider receives the supplied briefing evidence when enabled.
- **Vehicle access is read-only.** The research workers receive scoped inputs under the Pi's governance. They do not issue vehicle commands or promote models.

More in [architecture](docs/ARCHITECTURE.md), [configuration](docs/CONFIGURATION.md), and [privacy](PRIVACY.md).

## Winter Intelligence and learned forecasts

Winter Readiness combines projected pack temperature, SOC, charging constraints, readiness limits, and available departure evidence. The dashboard shows why a forecast may be unavailable and preserves the distinction between measured and projected conditions. Learned forecasts and local baseline models are compared on time-ordered data. Prediction audits capture issue time, target time, generation, and the actual value when a qualified outcome is available.

| Domain | Research focus |
| --- | --- |
| Battery thermal | Level 1 heat, parked cooling, pack-to-ambient gradients, charge-complete retention, and thermal transitions supported by measured data |
| Battery SOC | One- and three-hour SOC residuals, charging and parked regimes |
| Cabin thermal | Ambient coupling and correction of historical forecast errors |
| Driving | Trip SOC consumption from scored trips. Trip kWh requires independently qualified energy-counter endpoints. |

<details>
<summary><strong>What happens when there is little evidence?</strong></summary>

Overlapping windows do not become independent days. The planner protects reserved test dates, refuses unmatched outcomes, and can report exhausted opportunities. Model errors and intervals are reported by cohort and horizon. A Tesla that is asleep or has gaps in telemetry can leave portions of the interface intentionally unavailable.

</details>

## Research and model governance

```mermaid
flowchart LR
    I["Issue a forecast and record the served model"] --> A["Join eligible measured outcome"]
    A --> Q["Find errors and evidence gaps"]
    Q --> R["Run reproducible Tier A studies"]
    R --> V["Pi verifies numerical results"]
    V --> H["Historical confirmation on held data"]
    H --> S["Eligible shadow candidate frozen before outcome"]
    S --> P["Prospective paired scoring"]
    P --> G["Separate production eligibility decision"]
    V --> Q
```

V10 schedules distinct residual and physical-model comparisons against measured history, routes work to capable workers, and can generate a follow-up from the first result. The Pi controls evidence partitions, lease expiration, deduplication, and acceptance. Research results do not change the served forecast automatically. The release differentiates ordinary live assignments, exploratory accelerator comparisons, and prospective evidence.

The reference V10 run produced **13 verified cross-domain assignments**, **14 native thermal jobs**, and a physical CPU/GPU/HTP comparison covering **244 matched model-window pairs per backend**. Serialized HTP context reuse lowered median interpreter setup from **716 ms to 563 ms** in that test. Large-batch crossover and continuous high utilization remain open. See the [release evidence and limitations](docs/V2_PREVIEW_6_RELEASE.md).

## Phone and watch

<p align="center">
  <img src="docs/images/v10/phone-companion.webp" width="250" alt="GHOST V10 Android companion connected to the reference Core">
  <img src="docs/images/v10/phone-compute.webp" width="250" alt="GHOST V10 Android Compute Intelligence dashboard">
  <img src="docs/images/v10/wear-readiness.webp" width="230" alt="GHOST readiness app running on a Wear OS emulator">
</p>

| App | Installation and day-to-day use |
| --- | --- |
| **GHOST Companion 0.9.7** | Install the phone APK, open Connection settings, and enter your Core's base URL. Sync publishes readiness data to Wear OS and can run periodically or in continuous bridge mode. |
| **GHOST Wear 0.8.0** | Install the Wear APK on the watch, open it once, and optionally add the readiness tile. The phone publishes snapshots through Google's Wearable Data Layer. The watch can request a refresh through the phone. |
| **Compute Intelligence** | On the phone, inspect connectivity, battery and thermal policy, active work, hardware evidence, and results. Research enrollment is opt-in and uses the private Tailnet route. |
| **Core web apps** | Open the Core's dashboard and research panels directly on a trusted route. A separate browser app install is unnecessary. |

The new V10 pair uses package identifier `com.ghost.winter`. The earlier public Java companion used a different identifier and can coexist. For the V10 pair, Android upgrades and phone-to-watch Data Layer compatibility depend on matching signing identities. See [mobile installation](docs/GHOST_V10.md#android-and-wear-os) and [Wear OS instructions](docs/WEAR_OS.md).

### CPU, CUDA, Adreno, and Hexagon

| Backend | Use and limits |
| --- | --- |
| **Pi / CPU** | Core runtime, data qualification, research coordination, and numerical verification |
| **Desktop CPU / Maxwell CUDA** | Fit studies, physics replay, ensembles and native thermal search. Reference GPU is a GTX TITAN X with sm_52. |
| **Phone ARM CPU** | Routine fitting and replay, especially for small tasks or when power policy limits accelerators |
| **Adreno GPU** | OpenGL ES compute for qualified replay. Actual dispatch depends on numerical parity, power policy, and measured efficiency. |
| **Qualcomm Hexagon HTP** | QNN/LiteRT delegated neural inference with fixed-shape batches and compiled-context caching. The verified path does not train on the NPU. |

### Voice and alerts

Winter Readiness exposes advisory events and forecast context. Supported browsers can read configured alerts aloud. Optional local briefing components can use a configured model such as Qwen3.5 4B to explain evidence and uncertainty. The watch and phone have separate notification, background execution, and voice settings. Availability depends on the device, installed voice engine, permissions, and connectivity.

## Stack and deployment

| Layer | Stack |
| --- | --- |
| Core runtime | Python, Flask, SQLite, NumPy, scikit-learn, and PyTorch |
| Web and operations | JavaScript, HTML, CSS, Bash, systemd, and optional Tailscale |
| Desktop research | Python and native CUDA C / PTX through the NVIDIA driver; optional restricted worker enrollment |
| Mobile | Kotlin, AndroidX WorkManager, Google Play Services Wearable, OpenGL ES, LiteRT, and Qualcomm QNN |
| Hardware | Reference Pi 5 and Galaxy S25 Ultra; 64-bit Debian-compatible Core host; Android API 26+ for the phone UI, Android 10+ ARM64 for EDGE execution |

The preview ships the portable Core installer, desktop worker package, and the V10 research and mobile sources. The portable install starts the Core by itself. V10 EDGE setup is opt-in. The native TITAN sources are included as advanced research components, separate from the standard worker's setup.

## Documentation and releases

| Topic | Start here |
| --- | --- |
| V10 setup and evidence | [V10 operator guide](docs/GHOST_V10.md) · [Preview 6 release notes](docs/V2_PREVIEW_6_RELEASE.md) |
| Core installation and private access | [Install](docs/INSTALL.md) · [Configuration](docs/CONFIGURATION.md) · [Remote access](docs/REMOTE_ACCESS.md) |
| Design and capabilities | [Architecture](docs/ARCHITECTURE.md) · [Feature matrix](docs/FEATURE_MATRIX.md) · [Screenshot gallery](docs/SCREENSHOTS.md) |
| Mobile | [V10 source](companion/ghost-v10/) · [Wear OS](docs/WEAR_OS.md) · [Earlier Java companion](companion/android/) |
| Support and security | [Troubleshooting](docs/TROUBLESHOOTING.md) · [FAQ](docs/FAQ.md) · [Security](SECURITY.md) · [Third-party notices](docs/THIRD_PARTY_NOTICES.md) |
| Development | [Contributing](CONTRIBUTING.md) · [Changelog](CHANGELOG.md) · [All releases](https://github.com/prokyle123/tesla-intelligence-core/releases) |

The **v1.0.0** line remains the stable release. **V2 Preview 6** is the newest public development release. Vehicle telemetry coverage and eligible research opportunities vary by installation. Tesla Intelligence Core is an independent project, distributed under the [MIT license](LICENSE).
