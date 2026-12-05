# Architecture and evidence

```mermaid
flowchart LR
    T[Tessie API] --> C[Live telemetry collector]
    T --> H[Historical reconciliation]
    C --> E[Timestamp and provenance qualification]
    H --> E
    E --> P[Production forecast and approved models]
    P --> W[Winter Readiness]
    P --> F[Issue-time forecast ledger]
    E --> F
    E --> R[Research scheduler and evidence transfer]
    R --> A[Optional Linux CPU or CUDA worker]
    A --> M[Experimental particle and inversion models]
    M --> S[Scientific validation and shadow archive]
    F --> S
    S --> G[Governance and explicit approval]
    G -. reviewed production approval .-> P
    E --> B[Deterministic evidence briefing]
    B --> I[Optional local or remote LLM commentary]
    B --> D[Dashboard briefing]
    I --> D
```

The primary host owns the telemetry store, issued forecasts, outcome matching, and production approvals. Historical imports reconcile sampling gaps and retain source labels. A provider measurement time, reception time, and supplemental measurement time can describe different events. Qualification uses measurement provenance and operating conditions.

The research worker receives a bounded evidence exchange over SSH. The Pi verifies the desktop host key. An enrolled public key on the desktop runs a restricted exchange command. Work and receipts are checkpointed independently of production serving. Disconnection leaves the core running. The installed V7.1 desktop code includes CPU replay, optional CUDA particle and inversion workloads, and a cooperative lease for inference integrations that use it. SMC² is a CPU research prototype.

| Evidence | Meaning |
| --- | --- |
| Measured observation | A reported sensor value with its own timestamp and source. |
| Inferred thermal state | A modeled state or parameter consistent with assumptions and observations. |
| Conditional forecast | A frozen forecast with explicit operating, weather, or charging assumptions. |
| Retrospective development result | Replay against data that already exists, including internal chronological holdouts. |
| Prospective validation | A prior immutable issue matched to a later independently qualified observation. |
| Approved production model | A model eligible for serving under an explicit governance decision and its supported conditions. |

No experiment can approve itself. An inference briefing summarizes verified evidence separately from forecast generation. The evidence brief remains available if the model runtime disconnects or commentary is rejected.

## Scientific limits

Simple persistence or retention baselines may outperform complex experiments. Compute throughput measures execution and GPU work may take longer than CPU work for small workloads. Overnight accuracy and uncertainty calibration need additional independent outcomes. Duration-aware preconditioning collects evidence and learns in shadow mode at 1, 3, 5, 10, 15, 20, and 30 minutes, with separate post-heating observations. Its predictive accuracy is unestablished. Ensemble inversion remains development-only. Vehicle sleep, provider caching, API limits, and missing or misaligned timestamps can suppress eligible forecasts.
