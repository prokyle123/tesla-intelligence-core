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
python3 scripts/render_engineering_scale.py docs/ENGINEERING_STATS.json docs/images/ghost-engineering-scale.svg
```

Use `--cloc-script /path/to/cloc` to run an explicit version with Perl. The JSON snapshot contains the source commit, language counts and inventory output.

## Predictive and research implementations

These seven reviewed families form a lower-bound inventory. Each row points to a concrete implementation. Multiple horizons, parameter sweeps, training runs and checkpoints do not add entries.

| Family | Example in the source |
| --- | --- |
| Persistence and exponential response baselines | [Operational trajectory and parked retention](../ghost_tesla_ai/thermal_trajectory.py) |
| Physical thermal networks | [One-, two- and three-state RC-style digital twins](../ghost_tesla_ai/thermal_twin.py) |
| Regularized linear residuals | [Ridge fitting and robust reweighting](../genesis/model_discovery.py) |
| Histogram gradient boosting | [scikit-learn backend](../ghost_tesla_ai/backends/sklearn_histgb.py) |
| Feed-forward neural networks | [MLP backend](../ghost_tesla_ai/backends/sklearn_mlp.py) and [direct/residual thermal MLPs](../ghost_tesla_ai/thermal_twin.py) |
| Recurrent neural networks | [PyTorch GRU backend](../ghost_tesla_ai/backends/torch_gru.py) |
| Weighted ensembles | [Nonnegative thermal ensemble weighting](../ghost_tesla_ai/thermal_twin.py) |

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
