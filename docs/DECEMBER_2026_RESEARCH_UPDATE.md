# December 2026 — GHOST Adaptive Intelligence & Research Lab

**Release preparation / development update · December 1, 2026**

This document records the developer's reported live acceptance. It is not a claim that the public repository currently installs the new system. Internal Adaptive Intelligence V4.5 and thermal research V5.2 labels are separate from public semantic versioning. The proposed next public release is **v2.0.0**, subject to the existing [V2 release gates](V2_RELEASE_GATES.md); use a clearly labeled prerelease if packaging validation is incomplete.

## What changed

- Adaptive Intelligence selects evidence-constrained investigations and creates guarded natural-language briefings. Qwen is an investigator, not the numerical forecast engine; memory retrieval is not LLM weight training.
- The Pi collects telemetry, stores local history, serves production forecasts, scores outcomes and governs candidate promotion.
- The optional desktop evaluates CUDA parameter sweeps, CPU replay and experimental thermal models. It is never required for core production operation.
- The Research Lab reconciles distinct replay and fit ledgers, preserves cumulative completed CUDA paths and receipts, and explains research status without inventing evidence.
- The scheduler suppresses duplicate experiments and waits for qualifying cohorts or sufficient new verified visits. The reported repeat-sweep gate is four additional verified visits.
- All experimental thermal candidates stay in shadow mode. Read-only vehicle operation and the existing production model remain intact.

## Architecture

```mermaid
flowchart TD
  A[Tessie / TeslaMate telemetry] --> B[Pi: private history]
  B --> C[Pi: production forecasts and readiness]
  C --> D[Freeze predictions and score observed outcomes]
  B --> E[Evidence and research scheduler]
  D --> E
  E --> F[Optional desktop: CUDA / CPU research]
  F --> G[Verified experiment receipts and shadow candidates]
  G --> H[Pi: validation and governance]
  H --> E
  H -. independently qualified promotion .-> C
  B --> I[Guarded intelligence briefings]
  C --> J[Dashboard]
  I --> J
  G --> J
```

## Development acceptance and research baseline

| Measure | Before research repair | December 1 baseline |
| --- | ---: | ---: |
| Cumulative completed CUDA paths | 40,960 | 64,360 |
| Historical replays displayed | 0 (incomplete accounting) | 162 |
| Residual model fits displayed | 0 (incomplete accounting) | 91 |
| New CUDA result receipts | 0 | 4 |

| New CUDA study | Paths |
| --- | ---: |
| Level 1 charging, 6h | 5,760 |
| Level 1 charging, 3h | 7,488 |
| Level 1 charging, 1h | 9,648 |
| Parked cooling, 1h | 504 |
| **Total** | **23,400** |

Developer-reported checks: worker restart and counter persistence, independent Pi operation during controlled loss of desktop connectivity, local Qwen briefing fallback, automatic reconnect, HTTP 200 health/winter/readiness routes, duplicate prevention, scheduler follow-up, and correction of the legacy V5 GPU compatibility probe. Pi reported no failed services. These checks describe the live development deployment, not a clean public installation.

## Archived model comparisons

Mean absolute error (MAE, °F; lower is better).

| Research comparison | Baseline | Candidate |
| --- | ---: | ---: |
| Passive Level 1, 1 hour | 0.950 | 0.797 |
| Passive Level 1, 6 hours | 4.280 | 2.408 |
| Parked, 1 hour | 2.400 | 0.405 |
| Desktop CPU replay, 219 windows | 1.420 | 0.672 |

The parked study used six previously evaluated holdout visits. Three-hour interval coverage was 10/13 visits and remained below target. Historical scores do not prove future accuracy; compare frozen prospective forecasts on independent observations before promotion. Counts of paths, replays and fits are different units and must not be interpreted as independent sample sizes.

The December 1–4 72-hour observation window began at 00:20:52 CST. Evaluate new scored outcomes, evidence coverage, calibration, resource use and automatic research scheduling without changing the production model.

## Public release checklist

- [ ] Reconcile current Pi and optional desktop worker source with main and prior integration work; preserve all existing public features.
- [ ] Export source-only, review licensing and remove tokens, keys, private IPs, hostnames, vehicle identifiers, route data, databases, logs and personal model artifacts.
- [ ] Package portable optional intelligence and desktop worker installation, authentication and configuration; core installation remains independent.
- [ ] Verify schema migrations, upgrade/rollback, fresh install, service health and disconnection on test installations.
- [ ] Capture actual latest Research Lab, experiments/controls, Winter Readiness and intelligence screenshots; crop browser chrome and redact private identifiers. Preserve existing screenshot archive.
- [ ] Run public exposure scanner, smoke CI, regression tests and documentation/link checks.
- [ ] Update VERSION, release notes, installer documentation and feature matrix only when source and packaging match the intended release.
- [ ] Publish GitHub release/tag with accurate acceptance status and appropriate source artifacts; do not overwrite earlier tags.
- [ ] Preserve the live development deployment and the independent prospective research observation period.

Do not run vehicle control commands or publish the operator's private telemetry. See [Privacy](../PRIVACY.md), [Security](../SECURITY.md) and [V2 release gates](V2_RELEASE_GATES.md).
