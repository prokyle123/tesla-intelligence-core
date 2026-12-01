# Tesla Intelligence Core v2.0.0-preview.2

**Adaptive Intelligence & Autonomous Research** · Public integration prerelease

This preview brings the December Research Lab and adaptive intelligence source into the public tree. For an established installation, keep using [v1.0.0](https://github.com/prokyle123/tesla-intelligence-core/releases/tag/v1.0.0) until the ARM64 bare-metal install, service upgrade and rollback gates are complete. The preview includes a separate-directory staging path for local testing.

## What’s included

- Adaptive Intelligence briefings, measured anomaly investigations, verified historical memory and evidence-guarded Qwen commentary. The optional model service accepts a separately installed model. This release distributes source only.
- Winter Readiness thermal trajectories, verified forecast outcome recording, Level 1 charging analysis and matched forecast scoring.
- A Pi-local Research Lab with durable replay history, walk-forward evaluation, provisional uncertainty estimates, residual and ensemble trials, and a private controls surface.
- An optional CUDA research worker. The Pi continues collecting telemetry and serving production forecasts if the worker is absent. The shadow research paths leave existing production model approval in place.
- Portable service templates, a source staging and rollback utility, a privacy scan, regression tests, and public documentation captures.

## Measured development evidence

The December development runs recorded 23,400 CUDA paths across four distinct jobs on a GeForce GTX TITAN X. The cumulative ledger reached 64,360 paths and persisted across a worker restart. Four Lab architecture trials added 60 residual fits, bringing the Lab total to 91. These are past development-system measurements. Fresh installations start with empty local history.

In chronological archived Level 1 comparisons, median residual MAE was 0.797°F and 2.408°F at one and six hours, versus 0.953°F and 4.275°F for persistence. The three-hour ambient ridge interval covered 10 of 13 archived visits. These cohorts were reused for retrospective architecture research. Independently scored prospective predictions and an explicit approval are still required before production use.

## Validation limits

The regression suite and isolated source staging, update, rollback, and Flask health checks run without vehicle credentials. The previously deployed Pi and desktop acceptance establishes the provenance of the research path, while this public integration still needs an independent bare-metal install, reboot, service upgrade and rollback test. Optional model setup and sign-off remain open. See the [install guide](INSTALL.md), [stable release gates](V2_RELEASE_GATES.md), and [dependency notices](THIRD_PARTY_NOTICES.md).

The source archive and SHA256 manifest accompany this preview. Vehicle records, model weights, credentials, host identity, and installation state are kept local. Gallery images show the current app rendered with clearly labeled synthetic inputs.
