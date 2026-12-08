# GHOST Intelligence | User and operator manual
**December 7, 2026 — reference-system documentation update; not a new stable release.**

[Home](../README.md) · [Developer reference](GHOST_V2_DEVELOPER_MANUAL.md) · [Existing installation guide](INSTALL.md) · [All releases](https://github.com/prokyle123/tesla-intelligence-core/releases)

## Contents
1. [Installation](#1-installation)
2. [First-time configuration](#2-first-time-configuration)
3. [Daily operation](#3-daily-operation)
4. [Forecast interpretation](#4-forecast-interpretation)
5. [Distributed research](#5-distributed-research)
6. [Phone and watch](#6-phone-and-watch)
7. [Privacy and HIVE](#7-privacy-and-hive)
8. [Maintenance and recovery](#8-maintenance-and-recovery)
9. [Troubleshooting](#9-troubleshooting)
10. [Glossary and release status](#10-glossary-and-release-status)

## 1. Installation
GHOST is a local, read-only Tesla intelligence platform. The reference host is a Raspberry Pi 5. Optional desktop and mobile research workers are not prerequisites for the Core.

### Published signed Core
Use a 64-bit Raspberry Pi OS Trixie or Debian 13 arm64 host with systemd, sudo, curl, Python 3.13 from APT, at least 4 GB installed RAM, 512 MiB available RAM and 4 GiB free storage. Open an interactive terminal on the host.

```bash
d=$(mktemp -d) && curl -q -fsSL --proto '=https' --proto-redir '=https' https://github.com/prokyle123/tesla-intelligence-core/releases/download/ghost-core-v0.8.28.5/install-ghost-core.sh -o "$d/install-ghost-core.sh" && bash "$d/install-ghost-core.sh"
```

The existing signed release has its own [installation, rollback and uninstall instructions](https://github.com/prokyle123/tesla-intelligence-core/releases/download/ghost-core-v0.8.28.5/INSTALL.md), [checksums](https://github.com/prokyle123/tesla-intelligence-core/releases/download/ghost-core-v0.8.28.5/SHA256SUMS) and [signature](https://github.com/prokyle123/tesla-intelligence-core/releases/download/ghost-core-v0.8.28.5/SHA256SUMS.sig).

### V10 development preview
The separate [V2.0.0 Preview 6](https://github.com/prokyle123/tesla-intelligence-core/releases/tag/v2.0.0-preview.6) includes additional experimental integration. Follow [V10 setup](GHOST_V10.md). Do not confuse the preview with the newer reference deployment described below. A consolidated V2 stable installer has not yet passed release acceptance.

## 2. First-time configuration
1. Select a supported telemetry source in the guided installer; use a read-only Tessie token for Tessie or an existing TeslaMate MQTT broker where supported.
2. Select a vehicle returned by the provider. Enter credentials only in the local installer, not in GitHub issues or chat logs.
3. Keep the Core dashboard private. On the host use http://127.0.0.1:8766/; follow [private access](REMOTE_ACCESS.md) for remote devices.
4. Let observed history accumulate. Verify source timestamps and plausible pack, ambient and charging values before relying on predictions.
5. Configure optional research workers only after the Core runs correctly. HIVE participation is separate and optional.

## 3. Daily operation
| Surface | What to inspect |
|---|---|
| Winter Readiness | Latest measurement, forecast trajectory, charging state, available departure score and confidence |
| Forecast audit | Issue time, target time, actual outcome, error and model generation |
| Research Lab | Desktop jobs, thermal simulations, verified results and pending workload |
| EDGE | Mobile/desktop availability, leases, accelerator receipts, research campaigns and waiting reasons |
| GENESIS (reference deployment) | Scientific memory, candidate investigations and prospective validation |
| Driver Briefing (reference deployment) | Advisory explanation of current conditions; separate application packaging remains outstanding |
| Companion and Wear OS | Current synchronized snapshot, forecast, charging, local alerts and background connection |

The [screenshot gallery](SCREENSHOTS.md) illustrates the published interfaces. Reference-deployment additions may not yet appear in the downloadable build.

## 4. Forecast interpretation
A forecast is conditional on measured inputs and modeled operating conditions. Temperature measurements are not predictions. A low-confidence continuation or unavailable forecast is preferable to an invented value. Check source age, charging input, operating regime and horizon.

The December 7 reference implementation removed the blanket one-hour post-drive suppression for eligible parked measurements. Its thermal-recovery model uses measured preconditions, ambient heat exchange, decaying residual heat and charging input when supported. It retains state, timestamp, continuity and equipment checks. Unsupported states may remain unavailable; limited evidence may result in conditional persistence. The change does not guarantee forecasts during driving or active conditioning.

For Level 1 charging, a plugged-in vehicle can still cool if heat loss exceeds available heat. Forecasts are advisory, not a vehicle-control or safety system. Verify actual vehicle conditions before making decisions.

## 5. Distributed research
The Core remains authoritative. Enrolled workers receive compatible research assignments and return results; the Pi verifies the receipts and numerical outputs. Keep the phone and desktop online if desired, but normal Core operation does not require them.

- Desktop: CUDA physical trajectory replay, parameter ensembles, coupled thermal model comparisons.
- Phone: ARM fitting/replay and compatible accelerated inference, including Qualcomm HTP and OpenGL ES where qualified.
- Continuous Research V1.2 reference update: expands distinct predeclared neural variants and matched desktop development experiments. It does not remove novelty or independent-evidence requirements.

A queue can legitimately fall to zero. The planner must not manufacture duplicate work solely to keep an accelerator busy. Completed batches are not certified models. Historical development results cannot alone justify production promotion. Automatic promotion of these research candidates remains disabled.

## 6. Phone and watch
Follow [the V10 companion guide](GHOST_V10.md#android-and-wear-os) and [Wear OS guide](WEAR_OS.md). Obtain APKs from a trusted release. The current reference phone source declares version 0.9.7. The watch and phone use a shared signing identity for their Data Layer connection. Do not install a differently signed update over an existing package without understanding migration consequences.

Enter your own Core URL, grant required background/notification permissions, verify sync and then add a watch tile. Keep research opt-in. When enabled, battery and temperature policy may reduce or suspend research. Backend selection depends on capability and verified execution, not merely a phone having an NPU.

## 7. Privacy and HIVE
Read [Privacy](../PRIVACY.md), [Security](../SECURITY.md) and [configuration](CONFIGURATION.md). Keep API keys, databases, location history, device identities and worker credentials private. Use a trusted local or authenticated private network. Do not expose worker endpoints directly to the internet. Public HIVE enrollment requires informed consent; review what the coordinator accepts and publishes. Local forecasting should remain available without HIVE.

## 8. Maintenance and recovery
Use the installation-specific backup and rollback procedures in [INSTALL.md](INSTALL.md). Preserve history, model artifacts, configuration and scientific memory before an upgrade. Do not run an installer over a live founder installation merely to test packaging.

On the Core host, non-mutating diagnostics include:
```bash
systemctl --failed --no-pager
systemctl --user --failed --no-pager
systemctl --user list-timers --all
free -h
uptime
```
Service names depend on the installed edition. Inspect a service with `systemctl status NAME` or `systemctl --user status NAME`; use the corresponding journal scope. Review and redact diagnostics before sharing. Allow active jobs to finish when practical; never delete a research ledger to restart a queue.

## 9. Troubleshooting
| Symptom | Check first |
|---|---|
| Stale readings | Provider timestamp, connection, parked sleep and history reconciliation |
| Unavailable readiness | Missing qualifying measurements or departure context; inspect reason |
| No new research | Worker heartbeat, capability, power policy, existing leases and evidence/novelty requirements |
| Phone disconnected | Companion foreground/bridge policy, Core URL and private network |
| Watch not updating | Phone sync, Data Layer signing identity, watch connection and permissions |
| High system load | Preserve production priority; avoid concurrent builds and heavy local experiments |
| Failed experimental service | Identify the actual failing unit and logs; do not reset production or erase history |

## 10. Glossary and release status
**MAE:** mean absolute error. **Persistence:** forecast unchanged from issue-time measurement. **Development cohort:** historical observations used to investigate models; not independent prospective proof. **Shadow model:** alternative evaluated without replacing the served forecast. **HTP:** Qualcomm Hexagon tensor accelerator. **Receipt:** returned job execution and result evidence. **Promotion:** explicit authorized change of the served model.

The current reference deployment and published installers are separate. This update documents collected source and reported reference behavior; it does not certify the future consolidated stable installer or promise equivalent hardware results on every device. See the [developer reference](GHOST_V2_DEVELOPER_MANUAL.md) for acceptance requirements.
