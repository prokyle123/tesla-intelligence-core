# GHOST Intelligence | Developer and scientific reference
**December 7, 2026 — live-source review, pre-release documentation.**

[Home](../README.md) · [User manual](GHOST_V2_USER_MANUAL.md) · [Architecture](ARCHITECTURE.md) · [Contributing](../CONTRIBUTING.md)

## Measured-only v3.0 readiness

`ghost_tesla_ai/readiness_now_v2.py` implements the deployed `measured-only-v3.0` kernel. It interpolates nonlinear policy curves and adds up to 55 points for charge, 35 for pack temperature and 10 for observed vehicle conditions. The lowest applicable charge, temperature or vehicle ceiling caps the score. Full component credit uses 80% charge and a 50°F pack as policy references. The breakdown records points lost to the ceiling separately.

Next Departure uses the same kernel with estimated charge and pack temperature. Current vehicle constraints carry through as a provisional baseline. The API and `ghost-winter-score-sampler.timer` record fresh scores in `now_score_samples_v3` and `score_samples_shared_v2`. Earlier tables are retained. Missing required inputs leave the score unavailable. Stale measurements add no history samples.

Forecast evidence separates replay from prospective scoring. Prospective evaluation freezes each issue before its target observation. User-facing Fahrenheit differences and prediction errors scale by 1.8 when converted from Celsius differences, without a 32-degree offset.

## Architecture and ownership
The Pi owns production forecast selection, telemetry, local history, scientific governance and job acceptance. Optional desktop and phone accelerators investigate scoped development questions. The Wear OS client displays synchronized data. The Core must operate when external workers disconnect.

```mermaid
flowchart TD
  A[Vehicle telemetry] --> B[Pi ingest and reconcile]
  B --> C[(Local observations)]
  C --> D[Production forecasts and readiness]
  D --> E[Web / phone / watch]
  D --> F[Forecast audit and realized outcomes]
  C --> G[Research coordinator]
  F --> G
  G <-->|Assignments and receipts| H[Desktop CPU / CUDA]
  G <-->|Assignments and receipts| I[Phone CPU / GPU / HTP]
  H --> J[Pi verification]
  I --> J
  J --> K[(Scientific memory)]
  K --> L[Development and independent shadow validation]
  L --> M[Separate authorized promotion decision]
  K --> G
```

## Source inventory
The December 7 private source review contained 967 recorded files across the Pi, mobile project, staging and tooling; all recorded SHA-256 hashes matched. The following counts include collected live Pi, GENESIS and mobile source extensions only, not previous release staging or tooling. Counts are physical lines including blanks/comments, not unique authored logical statements; staged variants and embedded markup may inflate totals. They are not GitHub language statistics or the size of a final portable package.

| Language | Files | Physical lines | Nonblank lines |
|---|---:|---:|---:|
| Python | 235 | 57,872 | 51,911 |
| HTML | 15 | 61,605 | 54,256 |
| JavaScript | 18 | 10,199 | 9,939 |
| CSS | 15 | 1,121 | 1,108 |
| Shell | 18 | 616 | 600 |
| Kotlin | 30 | 4,971 | 4,700 |
| Kotlin build DSL | 4 | 89 | 82 |
| Java | 1 | 497 | 421 |
| C++ | 1 | 45 | 42 |
| XML | 5 | 61 | 60 |
| **Total** | **342** | **137,076** | **123,119** |

All 235 collected live Python source files passed AST parsing in the review environment. That is a syntax check, not execution or release certification. CUDA kernels may be embedded in Python; they are counted by containing file extension.

## Runtime components
The collected reference source includes:
- `ghost_tesla_ai/`: configuration, collection, Tessie history, feature extraction, prediction, readiness, quality audits, neural challengers, thermal trajectories and research interfaces.
- `research-lab/`: desktop engine, restricted bridge, archive exchange, particle work, thermal fitting, native coupled CUDA, trajectory CUDA and TITAN discovery.
- `research-lab/edge-mobile/`: EDGE coordinator, eligibility, receipt verification, ridge studies, dense and sparse exploration, neural replay and dashboard.
- Reference GENESIS runtime: scientific memory, reasoning, model discovery, distributed discovery, prospective research, validation, autonomous campaigns and dashboard.
- Mobile Gradle modules: phone companion and wear app; shared-data is required by the Gradle configuration but omitted from the review export.
- systemd units: collection, training, web, Tessie history, thermal state, EDGE and optional GENESIS/TITAN schedules.

Directory names and installed paths vary between the founder deployment and the portable repository. Do not copy reference service units directly onto another host.

## Prediction methods and regime selection
The project combines physical and statistical models rather than assuming one neural network fits every operating state. Physical candidates include exponential thermal decay, coupled RC networks, parameter ensembles and measured charging response. The research source also contains ridge residual corrections, Huber-trained compact neural models, particle methods, feature ablation, chronological validation and day-balanced metrics.

The December 7 thermal recovery deployment uses qualified parked issue-time observations after driving; supported residual heat decays over time. The earlier blanket one-hour suppression was replaced without discarding validity checks. Conditional fallback is distinct from fitted recovery. Retain production selectors and uncertainty policies when editing experimental modules.

## GENESIS and continuous scheduling
`autonomous_campaigns.py` admits qualifying historical follow-ups using checksum-verified evidence. The existing independent evaluation-day gate is retained. The coordinator records admissions with queue entries and reconciles scientific memory; unavailable workers need not prevent admission.

`genesis_neural.py` uses predeclared weight perturbations and the existing trajectory replay protocol. It bounds pending work, deduplicates candidate weights per parent and uses admitted development panels rather than reserved prospective labels. The Continuous Research V1.2 update expands the perturbation grid; it does not change the wire protocol.

`titan_discovery.py` exploration revision 5 expands pre-issue contrasts and matched fit-cohort sensitivity. It validates the parent and manifest, preserves calibration and evaluation endpoints, and deduplicates by content. Its separate new-generation gate still requires qualifying independent evidence. The expanded search remains finite.

`edge_scheduling.py` uses worker capabilities and tier eligibility to select queued work. Device availability, supported protocols and power/thermal policies constrain actual dispatch.

## Evidence and promotion
Separate these concepts:
1. Numerical verification: the returned output is consistent with the assigned computation.
2. Development comparison: a candidate improves a score on an existing cohort.
3. Independent prospective validation: a frozen forecast is issued before the actual target is observed, and then scored.
4. Production promotion: an authorized deployment decision after eligibility, safety and regression checks.

Overlapping windows do not become independent days. Keep holdout labels out of training and selection. Preserve issue-time provenance, timestamps, cohort identity, checksums, model generation and matching baseline. No automatic promotion from the new research campaigns is enabled.

## Accelerator verification
Desktop CUDA jobs can use native kernels with independent Pi-side numerical checks. Phone HTP uses compatible delegated neural inference; the presence of hardware or delegate loading is not proof of execution. Report the recorded backend and actual receipt evidence. Distinguish job counts, inference counts, kernel time, wall time and utilization. The HTP path described here performs inference, not NPU training.

## Integration and data contracts
Consult [V10 setup](GHOST_V10.md), [configuration](CONFIGURATION.md) and the relevant source handlers for the published API contracts. Preserve schema version, worker class, dataset digest, lease lifecycle, receipt validation and private authentication. The live source and portable source are not interchangeable without reconciliation.

SQLite observations and research state must remain local unless explicitly authorized. Maintain consistent backups using the installed database procedure rather than copying an active WAL database as a lone file. Preserve migration compatibility and do not publish telemetry, scientific ledgers or live model artifacts.

## Testing and release acceptance
Recommended order:
1. Inventory files, licenses, dependencies and source deltas.
2. Reconcile changes against the portable source; resolve dependencies and configuration without importing owner-specific paths.
3. Execute compilation and focused existing regression tests in an isolated environment.
4. Run clean arm64 systemd install, upgrade preserving history/configuration, rollback, reboot and optional-worker tests.
5. Check real accelerator behavior and optional voice/fallback behavior where advertised.
6. Audit privacy, secrets, signatures, APK signing identity, third-party redistribution rights and public artifact integrity.
7. Build immutable versioned archives, checksum them, verify the public launcher and update the changelog and guides.

The collected historical V2 gate explicitly blocks stable publication absent independent clean-install/upgrade/rollback sign-off. It also expects hardware acceptance for reboot, real 4B inference/fallback, watchdog and privacy. Do not create a fabricated acceptance report. This review ran that gate; it correctly failed for absent sign-off.

## Current packaging gaps
The source export is a private review artifact, not a release archive. The earlier V2 builder references config, systemd, release-sidecars and image paths omitted from the filtered stage export. Mobile shared-data, Gradle wrapper JAR, model assets and APK bytes were not all collected. The separate Driver Briefing implementation is not included in the review export. Reconcile the actual installer and worker packages before changing the public version. The production Pi has not been changed by this review.

The existing signed Core and V10 Preview 6 remain available. Documentation updates do not certify a new stable release.
