<div align="center">

![GHOST Tesla Intelligence Core. A Raspberry Pi forecasts Tesla conditions and verifies optional CUDA and Android research. Native snapshots reach Wear OS.](docs/images/ghost-showcase.svg)

**Predict the vehicle. Investigate the physics. Verify the evidence.**

**71,509 authored code lines · 362 unique source files · 234 test declarations**
Measured from the published Preview 8 source. [Engineering inventory](docs/ENGINEERING_SHOWCASE.md).

[![Signed Core](https://img.shields.io/badge/CORE-0.8.28.5-20bfa9?style=for-the-badge)](https://github.com/prokyle123/tesla-intelligence-core/releases/tag/ghost-core-v0.8.28.5)
[![Latest research preview](https://img.shields.io/badge/RESEARCH-V2_PREVIEW_8-7c63df?style=for-the-badge)](https://github.com/prokyle123/tesla-intelligence-core/releases/tag/v2.0.0-preview.8)
[![License](https://img.shields.io/badge/LICENSE-MIT-334155?style=for-the-badge)](LICENSE)

[![Smoke tests](https://github.com/prokyle123/tesla-intelligence-core/actions/workflows/smoke.yml/badge.svg)](https://github.com/prokyle123/tesla-intelligence-core/actions/workflows/smoke.yml)

[Quick start](#quick-start) · [Engineering scale](#engineering-scale) · [Research methods](#research-methods) · [Android and Wear OS](#phone-and-watch) · [Manuals](#documentation-and-releases)

</div>

---

## Quick start

GHOST forecasts Tesla battery temperature, charging and departure readiness on a Raspberry Pi. The Pi owns telemetry and verifies research jobs. Desktop GPUs, Android, Wear OS and HIVE are optional.

**Qualified standalone path.** Use a Pi 5 with 64-bit Raspberry Pi OS Trixie or Debian 13 ARM64 and systemd. Configure Tessie during setup or start in local mode. Open **http://127.0.0.1:8766/** on the Pi, or forward that port over SSH. [Signed standalone installer](#install-ghost-core-08285).

**Latest public distribution.** Preview 8 is an experimental research release. The installer passed on Debian x86-64 with synthetic Tessie and MQTT telemetry. Physical ARM64 installation, Preview 8 mobile device and accelerator qualification, phone-to-watch delivery, and physical TITAN X verification remain open.

**Downloads.** [Android Companion 0.10.5 debug APK](https://github.com/prokyle123/tesla-intelligence-core/releases/download/v2.0.0-preview.8/GHOST-Companion-v0.10.5-proactive-debug.apk) · [Wear OS 0.10.0 debug APK](https://github.com/prokyle123/tesla-intelligence-core/releases/download/v2.0.0-preview.8/GHOST-Wear-v0.10.0-proactive-debug.apk) · [Core archive](https://github.com/prokyle123/tesla-intelligence-core/releases/download/v2.0.0-preview.8/ghost-tesla-core-v2.0.0-preview.8.tar.gz) · [Desktop worker archive](https://github.com/prokyle123/tesla-intelligence-core/releases/download/v2.0.0-preview.8/ghost-tesla-worker-v2.0.0-preview.8.tar.gz)

## One-command install

**GHOST 2.0 Preview 8** brings the deployed nonlinear readiness engine and newer native clients to a separate test installation. Run this on a clean 64-bit Debian or Raspberry Pi OS systemd host with `curl`, `openssl` and `python3`.

```bash
d=$(mktemp -d) && curl -q -fsSL --proto '=https' --proto-redir '=https' https://github.com/prokyle123/tesla-intelligence-core/releases/download/v2.0.0-preview.8/install-ghost.sh -o "$d/install-ghost.sh" && bash "$d/install-ghost.sh"
```

The launcher verifies a signed SHA-256 manifest and the selected archive. Guided setup uses your Tessie token or TeslaMate MQTT broker and prints the dashboard address after the health check. Use the signed [standalone Core installer](#install-ghost-core-08285) for the supported Raspberry Pi path.

[Preview 8 downloads](https://github.com/prokyle123/tesla-intelligence-core/releases/tag/v2.0.0-preview.8) · [Release notes](docs/V2_PREVIEW_8_RELEASE.md) · [Install, upgrade and rollback](docs/INSTALL.md) · [Hardware and test coverage](docs/COMPATIBILITY.md)

## Engineering scale

![GHOST Engineering Scale. 71,509 code lines, 362 unique source files and 234 test declarations. The linked inventory lists code lines for each language.](docs/images/ghost-engineering-scale.svg)

The Preview 8 source contains **246 Python modules**, **63 Kotlin files**, **64 static HTTP route declarations**, **24 systemd service templates** and **18 timers**. The readiness regression covers **16,362 grid cases** and **five critical-limit cases**. [Source commit, counts by language and reproduction commands](docs/ENGINEERING_SHOWCASE.md#source-measurement).

---

GHOST is a local Tesla forecasting platform and experimental scientific laboratory. A Raspberry Pi owns the telemetry, production forecasts and evidence. Optional desktop GPUs and mobile accelerators explore better predictive methods. Android and Wear OS bring the same intelligence with you.

| **01 / PREDICT** | **02 / DISCOVER** | **03 / VERIFY** |
| :--- | :--- | :--- |
| Battery and cabin thermal context, charging behavior and departure readiness | Physics-based digital twins, neural inference and distributed candidate search | Independent numerical receipts, chronological testing and prospective shadow forecasts |

## Intelligence in action

![Winter Readiness on the reference Raspberry Pi](docs/images/v10/winter-readiness.webp)

*Winter Readiness on the reference deployment.*

### 01 · Winter intelligence and thermal forecasting

| Forecast trajectory | Departure readiness |
| :---: | :---: |
| ![Neural forecasting interface](docs/images/v2-candidate/neural-forecasting.webp) | ![Departure readiness interface](docs/images/v2-candidate/departure-readiness.webp) |

**Right Now** scores measured state of charge, pack temperature and current vehicle limits. **Next Departure** uses the same `measured-only-v3.0` scoring kernel with estimated departure charge and pack temperature. Nonlinear credit curves reduce the score more sharply under low charge or cold-pack conditions. Critical conditions cap the score, and the new version starts its own history. The score is an engineering index with provisional policy curves. Driving-outcome calibration remains incomplete.

The dashboard also shows battery thermal trajectories, uncertainty, charge progress and learned departure patterns when the telemetry supports them. Forecast evidence tracks issued predictions against observed outcomes. Level 1 charging, parked recovery, and passive warming and cooling have dedicated research paths.

### 02 · Computational research and thermal digital twins

| TITAN X research | Ensemble and parameter investigation |
| :---: | :---: |
| ![Native desktop research dashboard](docs/images/v10/titan-research.webp) | ![Ensemble inversion research dashboard](docs/images/v2-candidate/ensemble-inversion.webp) |

Physical thermal networks, neural models, historical replay and native CUDA workloads investigate battery behavior. The research tree includes Maxwell-oriented TITAN X CUDA and fused compute code, plus an optional Windows RTX 3070 worker for certified residual studies. The Pi can run the Core and accept telemetry while every worker is offline.

### 03 · Distributed EDGE intelligence

| Distributed worker network | Accelerator evidence |
| :---: | :---: |
| ![EDGE worker network](docs/images/v10/edge-network.webp) | ![Recorded accelerator evidence](docs/images/v10/edge-accelerators.webp) |

The Pi dispatches compatible work to enrolled workers and verifies returned results. Supported phone research paths include ARM CPU, Adreno GPU and Qualcomm Hexagon HTP inference. Dispatch is bounded by power, thermal, capability and evidence policies.

### 04 · GENESIS and scientific governance

| Research opportunities | Independent validation |
| :---: | :---: |
| ![Cross-domain research opportunity registry](docs/images/v10/intelligence-opportunities.webp) | ![Validation and evidence dashboard](docs/images/v2-candidate/validation.webp) |

GENESIS schedules follow-up research, records evidence in scientific memory and compares challengers against current champions. Prospective evaluation scores frozen forecasts after observations arrive. Scoped promotion and rollback use eligibility, evidence and governance checks. Full portable service activation remains experimental.

### 05 · Intelligence on your phone and watch

<p align="center">
  <img src="docs/images/v10/phone-companion.webp" width="240" alt="Android companion">
  <img src="docs/images/v10/phone-compute.webp" width="240" alt="Mobile compute intelligence">
  <img src="docs/images/v10/wear-readiness.webp" width="210" alt="Wear OS readiness emulator">
</p>

The native Android app provides synchronized readiness and thermal views, forecast accuracy, research statistics, compute history and notifications. Wear OS brings readiness, forecast, charging, climate and thermal surfaces to the watch, with circular readiness rings, tiles and complications. The phone and watch builds share a signing identity for Data Layer delivery. Gallery images are earlier reviewed reference captures, including a watch emulator.

[Full screenshot gallery](docs/SCREENSHOTS.md) · [Mobile setup](docs/GHOST_V10.md#android-and-wear-os) · [Preview 8 release notes](docs/V2_PREVIEW_8_RELEASE.md)

---

## Choose your installation

| **Signed Core 0.8.28.5** | **GHOST 2.0 Preview 8** |
| :--- | :--- |
| Supported standalone Raspberry Pi path | Research preview with the updated readiness engine, native clients and optional worker source |
| [Install standalone Core](#install-ghost-core-08285) | [Install the signed preview](#one-command-install) |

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


| Next step | Guide |
| --- | --- |
| Set up telemetry, choose a vehicle, or deploy unattended | [Install and operations](docs/INSTALL.md) |
| Reach the Core from a phone or another computer | [Private remote access](docs/REMOTE_ACCESS.md) |
| Enable the V10 EDGE coordinator or an optional worker | [GHOST V10 setup](docs/GHOST_V10.md#enable-edge) |
| Upgrade an existing installation or roll back | [Upgrade and recovery](docs/INSTALL.md) |
| Inspect or download every release artifact | [Preview 8 release](https://github.com/prokyle123/tesla-intelligence-core/releases/tag/v2.0.0-preview.8) |

### HIVE research network

HIVE participation is optional. The local Core owns telemetry and research history. A deployment can opt in to cohort reporting through a compatible HTTPS coordinator that enforces consent and aggregate reporting controls. [HIVE privacy and setup](docs/GHOST_V2_USER_MANUAL.md#7-privacy-and-hive).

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

The Pi controls evidence partitions, lease expiration, deduplication and numerical acceptance. An accepted worker result can feed a candidate evaluation. Separate evidence gates govern deployment. The scoped Level 1 path can automatically promote a qualified challenger for its horizon and temperature band and roll it back on degradation or stale evidence. [Promotion and rollback implementation](ghost_tesla_ai/mobile_governance.py).

The reference V10 run produced **13 verified cross-domain assignments**, **14 native thermal jobs**, and a physical CPU/GPU/HTP comparison covering **244 matched model-window pairs per backend**. Serialized HTP context reuse lowered median interpreter setup from **716 ms to 563 ms** in that test. Large-batch crossover and continuous high utilization remain open. See the [release evidence and limitations](docs/V2_PREVIEW_6_RELEASE.md).

## Research methods

- **Thermal digital twin.** Conductance and capacity networks estimate pack trajectories. Charging power injects heat into the model, while the passive path follows pack-to-ambient retention. The state update propagates uncertainty and incorporates qualified pack observations.
- **Readiness and learning.** Nonlinear charge and thermal curves feed the capped readiness index. Operational baselines, ridge residuals, tree boosting, feed-forward networks, recurrent neural forecasts and ensembles cover different prediction tasks.
- **Scientific verification.** GENESIS compares physical and learned models through chronological replay, parameter search and prospective scoring. The Pi sets evidence partitions, verifies returned work and retains scientific memory. Candidate families share test horizons so evidence can be compared on like terms.

[Equations, seven reviewed model families and implementation links](docs/ENGINEERING_SHOWCASE.md#predictive-and-research-implementations).

## Phone and watch

| App | Installation and day-to-day use |
| --- | --- |
| **GHOST Companion 0.10.5** | Install the Preview 8 debug APK on a test phone and set the Core URL. The native app supports periodic or continuous Wear OS snapshot delivery. |
| **GHOST Wear 0.10.0** | Install the matching debug APK on a test watch. Add the readiness tile, try the forecasting and thermal screens, or select a complication. Snapshots travel through Google's Wearable Data Layer. |
| **Compute Intelligence** | On the phone, inspect connectivity, battery and thermal policy, active work, hardware evidence, and results. Research enrollment is opt-in and uses the private Tailnet route. |
| **Core web apps** | Open the Core's dashboard and research panels directly on a trusted route. A separate browser app install is unnecessary. |

The native pair shares application ID `com.ghost.winter` and a debug signer. In-place Android updates and phone-to-watch synchronization depend on signing compatibility. The earlier Java companion uses a separate identifier. The owner confirms the already deployed Android phone continues processing GHOST research jobs. That evidence applies to production. Independent qualification of the newly published APK and its watch delivery remains open. [Mobile setup](docs/GHOST_V10.md#android-and-wear-os) · [Wear OS setup](docs/WEAR_OS.md).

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

## Technology stack

**Languages and runtime**
![Python](https://img.shields.io/badge/Python-core-163b49?logo=python)
![Kotlin](https://img.shields.io/badge/Kotlin-native-163b49?logo=kotlin)
![Java](https://img.shields.io/badge/Java-legacy%20client-163b49)
![JavaScript](https://img.shields.io/badge/JavaScript-dashboards-163b49?logo=javascript)

**Learning and simulation**
![PyTorch](https://img.shields.io/badge/PyTorch-GRU-11615b?logo=pytorch)
![scikit-learn](https://img.shields.io/badge/scikit--learn-model%20fitting-11615b?logo=scikitlearn)
![NumPy](https://img.shields.io/badge/NumPy-numerical%20research-11615b?logo=numpy)
![Digital twins](https://img.shields.io/badge/Thermal-digital%20twins-11615b)

**Compute and native apps**
![Pi](https://img.shields.io/badge/Raspberry%20Pi-Core-224a68?logo=raspberrypi)
![CUDA](https://img.shields.io/badge/NVIDIA-CUDA-224a68?logo=nvidia)
![HTP](https://img.shields.io/badge/Qualcomm-Hexagon%20HTP-224a68)
![Adreno](https://img.shields.io/badge/Adreno-OpenGL%20ES-224a68)
![Android](https://img.shields.io/badge/Android-Companion-224a68?logo=android)
![Wear OS](https://img.shields.io/badge/Wear%20OS-native-224a68)

**Infrastructure and integrity**
![Flask](https://img.shields.io/badge/Flask-HTTP%20API-334155?logo=flask)
![SQLite](https://img.shields.io/badge/SQLite-local%20evidence-334155?logo=sqlite)
![systemd](https://img.shields.io/badge/systemd-services%20and%20timers-334155)
![MQTT](https://img.shields.io/badge/MQTT-TeslaMate-334155)
![Integrity](https://img.shields.io/badge/Release-Ed25519%20%2B%20SHA--256-334155)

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
| Updated manuals | [User and operator guide](docs/GHOST_V2_USER_MANUAL.md) · [Developer and scientific reference](docs/GHOST_V2_DEVELOPER_MANUAL.md) |
| Latest research preview | [Preview 8 release notes](docs/V2_PREVIEW_8_RELEASE.md) |
| V10 setup and evidence | [V10 operator guide](docs/GHOST_V10.md) · [Preview 6 release notes](docs/V2_PREVIEW_6_RELEASE.md) |
| Core installation and private access | [Install](docs/INSTALL.md) · [Configuration](docs/CONFIGURATION.md) · [Remote access](docs/REMOTE_ACCESS.md) |
| Design and capabilities | [Architecture](docs/ARCHITECTURE.md) · [Feature matrix](docs/FEATURE_MATRIX.md) · [Screenshot gallery](docs/SCREENSHOTS.md) |
| Mobile | [V10 source](companion/ghost-v10/) · [Wear OS](docs/WEAR_OS.md) · [Earlier Java companion](companion/android/) |
| Support and security | [Troubleshooting](docs/TROUBLESHOOTING.md) · [FAQ](docs/FAQ.md) · [Security](SECURITY.md) · [Third-party notices](docs/THIRD_PARTY_NOTICES.md) |
| Development | [Contributing](CONTRIBUTING.md) · [Changelog](CHANGELOG.md) · [All releases](https://github.com/prokyle123/tesla-intelligence-core/releases) |

The **v1.0.0** line remains the stable major release. Vehicle telemetry coverage and eligible research opportunities vary by installation. Tesla Intelligence Core is an independent project distributed under the [MIT license](LICENSE).
