# Tesla Intelligence Core v2.0.0-preview.6 · GHOST V10

This is the newest V2 preview. [v1.0.0](https://github.com/prokyle123/tesla-intelligence-core/releases/tag/v1.0.0) remains the stable line.

## Highlights

- Cross-domain planning for pack temperature, cabin temperature, battery SOC, and trip SOC consumption.
- Pi-owned evidence governance, reproducible assignments, compute-time backlog estimates, leases and compatible-worker recovery.
- Native TITAN thermal research, independent trajectory verification, and physically demonstrated Adreno and Qualcomm Hexagon inference.
- Optional GHOST Android companion 0.9.7 and matching Wear OS 0.8.0 packages, with recipient-configurable Core settings.
- New homepage, architecture diagrams, live lab captures, and mobile and watch documentation.

## Install and downloads

Use a sudo-enabled 64-bit Debian or Raspberry Pi OS systemd host. Run:

```bash
installer=$(curl -fsSL https://github.com/prokyle123/tesla-intelligence-core/releases/download/v2.0.0-preview.6/install-ghost.sh) && bash -c "$installer" install-ghost.sh
```

The launcher verifies the archive checksum before setup. Tessie and TeslaMate MQTT are supported. The standard install starts the Core and local dashboard. Worker services are optional. [Setup, upgrades and rollback](https://github.com/prokyle123/tesla-intelligence-core/blob/v2.0.0-preview.6/docs/GHOST_V10.md).

| Asset | Purpose |
| --- | --- |
| `ghost-tesla-core-v2.0.0-preview.6.tar.gz` | Core, setup files, V10 sources and public docs |
| `ghost-tesla-worker-v2.0.0-preview.6.tar.gz` | Portable Linux desktop worker and advanced native sources |
| `install-ghost.sh` | Verified guided bootstrap |
| `GHOST-Companion-v0.9.7.apk` | Android phone and optional EDGE client |
| `GHOST-Wear-v0.8.0.apk` | Wear OS companion |
| `SHA256SUMS` | Checksums for the uploaded release assets |

## Reference-system verification

The deployed V10 reference system verified 13 CPU study assignments and completed 14 native thermal jobs. The physical phone compared 244 matched predictions on ARM, Adreno and Hexagon. HTP maximum disagreement was 0.000399 °C for temperature and 0.000460 percentage points for SOC. Median cached interpreter setup was 563 ms, down from 716 ms on the first graph creation. Automatic accelerator crossover thresholds and sustained backlog targets were not established. Trip kWh requires verified energy-counter endpoints.

The historical comparisons are exploratory and did not authorize production model promotion. The public source includes configurable endpoint and installation adaptations. Physical reference measurements describe the reference deployment; they do not imply that a fresh Core contains the same private archives or qualified workload.

See the [README and gallery](https://github.com/prokyle123/tesla-intelligence-core/tree/v2.0.0-preview.6#readme) for screenshots, architecture, and device compatibility.
