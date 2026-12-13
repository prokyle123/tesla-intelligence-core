# GHOST engineering inventory

The measured tree is [Preview 8 at `1e0ed5f`](https://github.com/prokyle123/tesla-intelligence-core/tree/1e0ed5fa9204b74ed694856db54a41697c38418e). The figures describe public implementation source. Deployment availability depends on installer, telemetry, and hardware.

## Source measurement

| Language | Unique files | Code lines |
| --- | ---: | ---: |
| Python | 246 | 46,237 |
| HTML | 10 | 8,530 |
| Kotlin | 63 | 6,859 |
| JavaScript | 11 | 5,158 |
| Java | 6 | 2,729 |
| Bourne Shell | 10 | 996 |
| CSS | 9 | 628 |
| PowerShell | 4 | 234 |
| DOS Batch | 1 | 54 |
| C++ | 1 | 42 |
| CUDA | 1 | 42 |
| **Total** | **362** | **71,509** |

The generator reads regular tracked Git blobs at the selected commit and uses cloc 2.04 code lines, excluding blank and comment lines. It filters to recognized authored source types and excludes binary assets, vendored and generated directories, Gradle wrappers, lockfiles, and dependency trees. It excludes 13 identical source files after normalizing line endings and surrounding whitespace. Divergent implementations remain in the source count. The published legacy Java companion is included as authored source. Embedded SQL, GLSL and PTX count with their host language. Mixed HTML follows cloc classification.

| Inventory | Scope |
| --- | --- |
| 64 static HTTP route declarations | Unique literal route decorator signatures per Python module under the Core, GENESIS, optional intelligence and release sidecars. Includes dashboards and API routes. Dynamic registration, expanded methods and runtime reachability are outside this count. |
| 24 service and 18 timer templates | Shipped managed templates under `systemd/templates`. Enabled units depend on installation and profile. |
| 7 phone manifest components | 2 activities, 4 services and 1 receiver. Dependency-injected manifest components are excluded. |
| 1 watch tile provider and 3 complication providers | The tile offers current readiness, charge, pack temperature and departure readiness modes. The native activity adds forecast, charging, climate and thermal views. |
| 183 Python test declarations and 51 JVM test annotations | Static inventory, including fixtures requiring separate hardware or private data. These counts are independent of executed test results. |
| 16,362 readiness grid cases and 5 critical-limit cases | [Readiness regression source](../tests/test_readiness_measured_v3.py). The grid spans 101 charge values, 81 temperatures and two heater-limit conditions. |
| 45 documentation files and 85 configuration files | Separate Markdown and configuration counts with 2,437 and 1,813 nonblank lines respectively. |
| 9 uploaded Preview 8 assets | Includes installer, archives, APKs and integrity files. GitHub-generated source snapshots are excluded. |

Reproduce the count with Python 3, Git, [cloc 2.04](https://github.com/AlDanial/cloc/releases/tag/v2.04) and, for the asset count, GitHub CLI:

```bash
gh api repos/prokyle123/tesla-intelligence-core/releases/480028448 > release.json
python3 scripts/project_stats.py --ref v2.0.0-preview.8 --release-assets release.json > docs/ENGINEERING_STATS.json
python3 scripts/render_engineering_scale.py docs/ENGINEERING_STATS.json docs/images/ghost-engineering-scale.svg --panels
```

Use `--cloc-script /path/to/cloc` to run an explicit version with Perl. The JSON snapshot contains the source commit, language counts and inventory output.

## Operational Research & Compute Scale

The owner-provided Android Science dashboard dated **December 12, 2026** recorded **7,025 Pi-accepted research jobs** and **7,383,899 verified inferences** for its 30-day window. The report showed CPU, GPU and Qualcomm HTP/NPU execution. Its exact per-processor totals were unavailable from the supplied screenshot evidence.

The [Android Science implementation](../companion/ghost-v10/phone-companion/src/main/java/com/ghost/winter/phone/EdgeResearchHome.kt) counts locally visible jobs with a Pi acceptance acknowledgement. Its inference series sums reported inference counts from accepted replay jobs. The inference count has units of replay inferences. Training steps, simulation evaluations and row-gradient updates have their own series.

### Separate Pi EDGE History API snapshot

A read-only request to the reference deployment’s EDGE history endpoint for `range=30d` returned a window from **November 13, 2026 03:53:12 UTC** to **December 13, 2026 03:53:12 UTC**. The latter was December 12 at 9:53 p.m. Central Standard Time. The [history implementation](../release-sidecars/edge-v10/edge_dashboard.py) builds time buckets from submitted jobs, study creation and scored-issue records. This Pi-side dataset has different filters from the phone dashboard, so the two sets of totals stand independently.

| Pi EDGE aggregate | 30-day count | Definition |
| --- | ---: | --- |
| Certified ridge candidate fits | 678 | Sum of candidate-fit counts on submissions carrying `PI_RIDGE_CERTIFIED`. A job can include multiple fits. |
| Created EDGE study records | 11,794 | Study records created in the window, regardless of completion status. |
| Scored shadow issues | 29 | Shadow and feature-shadow issues scored in the window. Scoring supplies evidence for evaluation. |
| ARM CPU-tagged submitted rows | 4,591 | Submitted rows with `ARM CPU` in their receipt backend field. |
| GPU-tagged submitted rows | 292 | Submitted rows with `OpenGL ES GPU` or `NVIDIA CUDA` in their receipt backend field. |

The history endpoint sums receipt counts for those named CPU and GPU tags only. It exposes no equivalent HTP aggregate. It supplies bucket averages for job elapsed time without the per-bucket timing coverage needed to recover a total. No compatible 30-day aggregate was available for replay-job counts, training steps, simulation evaluations, gradient updates, execution time, or Pi verification timing. These observations describe a single historical reference deployment. They establish neither HIVE-wide activity nor expected throughput for another installation.

The [sanitized snapshot data](OPERATIONAL_RESEARCH_SNAPSHOT.json) and pinned engineering inventory reproduce the README asset:

```bash
python3 scripts/render_engineering_scale.py docs/ENGINEERING_STATS.json docs/images/ghost-engineering-scale.svg --operations-snapshot docs/OPERATIONAL_RESEARCH_SNAPSHOT.json
```

## Predictive and research implementations

This taxonomy groups the audited implementations by modeling approach. Each row points to a concrete implementation. Horizons, parameter sweeps, training runs and checkpoints do not add architectures. The worker portfolio contributes research candidates whose eligibility depends on their own evidence and deployment gates.

| Family | Example in the source |
| --- | --- |
| Persistence and exponential response baselines | [Operational trajectory and parked retention](../ghost_tesla_ai/thermal_trajectory.py) |
| Physical thermal networks | [One-, two- and three-state RC-style digital twins](../ghost_tesla_ai/thermal_twin.py) |
| Regularized and robust residual regression | [GENESIS ridge and robust reweighting](../genesis/model_discovery.py), [EDGE ridge studies](../release-sidecars/edge-v10/intelligence_research.py), and [scikit-learn ridge, Huber and quantile regression](../research-worker/v5/numeric.py) |
| Boosted regression trees | [Histogram gradient boosting backend](../ghost_tesla_ai/backends/sklearn_histgb.py) and [gradient boosting research candidate](../research-worker/v5/numeric.py) |
| Bagged and randomized regression trees | [Random forest and Extra Trees research candidates](../research-worker/v5/numeric.py) |
| Feed-forward neural networks | [Tabular Adam MLP challenger](../ghost_tesla_ai/backends/sklearn_mlp.py), [direct and residual L-BFGS thermal MLPs and fixed-width mobile replay](../ghost_tesla_ai/thermal_twin.py) |
| Recurrent neural networks | [PyTorch GRU backend](../ghost_tesla_ai/backends/torch_gru.py) |
| Weighted ensembles | [Nonnegative thermal ensemble weighting](../ghost_tesla_ai/thermal_twin.py) |

### Model architecture and training

| Implementation | Inputs, targets and fitting |
| --- | --- |
| [Multitask temporal GRU](../ghost_tesla_ai/backends/torch_gru.py) | Two default 64-unit GRU layers, layer normalization and a 48-unit SiLU head with dropout. [Training code](../ghost_tesla_ai/neural_v4.py) uses AdamW, Smooth L1 loss, gradient clipping, early stopping and a time-ordered validation split. It fits scalers on training data. Outputs are one- and three-hour SOC and pack temperature, plus one-hour cabin temperature. |
| [Tabular tree forecasts](../ghost_tesla_ai/backends/sklearn_histgb.py) | scikit-learn histogram gradient boosting using battery, charger, thermal, calendar and vehicle-state inputs. The [specifications](../ghost_tesla_ai/features.py) include general SOC, cabin and pack targets and conditional cold-soak, Level 1 charging, preconditioning and parked forecasts. |
| [Feed-forward challenger](../ghost_tesla_ai/neural_challenger.py) | scikit-learn `MLPRegressor` with 64 and 32 ReLU hidden units and Adam. Benchmarked on time-ordered tabular forecast data against existing baselines. |
| [Thermal-tree and linear residual research](../research-worker/v5/numeric.py) | Fit corrections to observed pack-temperature increments. Ridge penalizes large coefficients, Huber down-weights large errors and quantile regression targets the conditional median. Tree candidates assess nonlinear splits and ensembles. Serialized tree topology and coefficients are validated before use. |
| [Direct, residual and mobile thermal MLPs](../ghost_tesla_ai/thermal_twin.py) | The direct and residual branches use four hidden units with L-BFGS. The residual objective adjusts the physical forecast within bounds, with out-of-support features falling back to physics. A distinct six-unit, fixed-width FP32 mobile replay contract targets small-batch inference. |
| [Native search and simulation](../research-worker/native-v10/native_search.py) | CPU and CUDA objective paths assess constrained thermal parameters and replay the selected candidates on held data. [Particle inference](../research-worker/native-v10/particle.py) evolves parameters and state, tracks effective sample size and resamples systematically. |

The configured GRU input schema concatenates 53 tabular features, 24 neural context features, two departure features and sample age. The resulting 80 columns describe the declared new-artifact input contract. Older model artifacts can carry their own feature lists. Signal families cover SOC and usable energy, pack/ambient/cabin temperatures and trends, voltage and current, charging state and power, conditioning and vehicle activity, calendar history and freshness. See [feature construction](../ghost_tesla_ai/features.py) and [sequence construction](../ghost_tesla_ai/neural_v4.py).

The [PyTorch MLP placeholder](../ghost_tesla_ai/backends/torch_mlp.py) is a reserved interface whose fit and predict methods raise errors. The trainable neural implementations above are the PyTorch GRU and scikit-learn MLP paths. Accelerator implementations have job-specific contracts. CPU and RTX CUDA can fit residuals, native CUDA runs thermal search and replay, Adreno uses OpenGL ES compute, and Hexagon HTP runs LiteRT/QNN inference. A GPU or NPU is optional for operational forecasts.

### Thermal simulation and uncertainty

The digital twin propagates an internal temperature vector through a conductance network. Over an interval with fixed ambient temperature and charging power, the implementation computes:

```text
T_next = T_ambient + A(dt) · (T_previous − T_ambient) + H(dt) · P_charge
```

`A(dt)` and `H(dt)` come from the eigendecomposition of the capacity-scaled conductance matrix and integration of each exponential mode. Passive cooling removes the charging heat term. Level 1 charge evidence constrains the warming regime. The recursive state update propagates covariance and assimilates a qualified pack observation. Scenario sampling and cohort-based error calibration support uncertainty estimates. See [the digital twin](../ghost_tesla_ai/thermal_twin.py) and [calibration code](../ghost_tesla_ai/thermal_calibration.py).

The readiness kernel allocates up to 55 points for charge, 35 for pack temperature and 10 for current vehicle conditions. Piecewise nonlinear charge and temperature curves award credit. The lowest applicable critical-condition ceiling caps the result. The same kernel scores Right Now and forecast-based Next Departure. The index is provisional and awaits fuller driving-outcome calibration. See [readiness scoring](../ghost_tesla_ai/readiness_now_v2.py) and [shared departure scoring](../ghost_tesla_ai/winter_shared_score_v1.py).

### Learning, verification and governance

Historical replay preserves chronological partitions and evaluates candidate errors against paired baselines. Residual learning estimates errors left by physical or existing forecasts. The research code includes robust regression, constrained parameter search, weighted ensemble fitting and sequential Monte Carlo with systematic resampling. Prospective scoring freezes the issue before the real outcome arrives. The [native research code](../research-worker/native-v10/), [GENESIS planner](../genesis/autonomous_campaigns.py), [scientific memory](../genesis/scientific_memory.py) and [prospective evaluator](../genesis/prospective_research.py) cover these paths.

The Pi retains forecast authority. It leases bounded jobs to optional workers and verifies their numerical receipts. Accepted research output can supply candidate evidence. The scoped Level 1 mobile governance path can automatically promote a challenger to its own horizon and temperature-band slot only after minimum-window, independent-day, paired improvement, bias and tail-error gates pass. It can roll back on significant degradation or stale evidence. See [mobile governance](../ghost_tesla_ai/mobile_governance.py), [neural governance](../ghost_tesla_ai/neural_governor.py) and [architecture](ARCHITECTURE.md).

## Hardware evidence

- **Preview 8 release qualification.** The public installer was exercised using Debian Trixie x86-64 and synthetic telemetry. Independent physical ARM64 installation remains open. The qualified ARM64 standalone path is signed Core 0.8.28.5.
- **Android and Wear OS.** The owner confirms the already deployed Android phone continues processing GHOST research jobs. This is operational evidence for that deployment. Preview 8 APKs are matched debug builds. Device installation, phone-to-watch delivery, and Preview 8 accelerator qualification remain open.
- **Worker hardware.** RTX 3070 Laptop GPU CPU/CUDA numerical parity passed locally. End-to-end RTX enrollment and physical TITAN X qualification remain open. EDGE source implements ARM CPU, Adreno OpenGL ES compute and Qualcomm Hexagon HTP inference paths. Pi CPU verification and the standalone forecast path operate independently of those workers.
