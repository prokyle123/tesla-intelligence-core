# GHOST V10 · Operations and deployment

This guide supplements the [guided Core install](INSTALL.md). Install the Core before adding optional workers. The Core serves Winter Readiness and the Research Lab without a phone, watch, desktop, or language model.

## What ships

| Part | Source or artifact |
| --- | --- |
| Core and browser panels | `ghost_tesla_ai/`, `web/`, and the versioned Core tarball |
| Enrolled Linux worker | Desktop worker tarball and `scripts/pair_worker.sh` |
| V10 EDGE coordinator, tests and acceptance scripts | `release-sidecars/edge-v10/` |
| Native TITAN research modules | `research-worker/native-v10/`. The advanced reference deployment uses its own governed service and matching native modules; the guided desktop installer sets up the portable worker. |
| Phone and watch | `companion/ghost-v10/`, plus debug phone and Wear OS APKs with a matching preview signer |
| Earlier Android dashboard | `companion/android/` retains the earlier Java client that uses a different application ID. |

## Enable EDGE

1. Install and enroll Tailscale on the Pi and both research peers. Keep the EDGE port private to the Tailnet. The on-device worker connects directly to an enrolled numeric Tailnet address. Forwarded requests are rejected by the coordinator.
2. After the guided Core install, run `sudo bash /opt/ghost-tesla-ai/scripts/enable-edge-v10.sh` on the Core host. It checks the address and installs the optional EDGE systemd service on port 8767. It leaves the Core's dashboard binding alone.
3. Enroll a worker with its actual Tailnet peer address. Replace the three environment variables with your deployment values. This example derives the desktop service account from the installed Core:

   ```bash
   core_user=$(systemctl show -p User --value ghost-tesla-ai-web.service)
   sudo -u "$core_user" env PYTHONPATH=/opt/ghost-tesla-ai \
     /opt/ghost-tesla-ai/venv/bin/python -B \
     /opt/ghost-tesla-ai/release-sidecars/edge-v10/edge.py \
     --enroll "$WORKER_NAME" --peer "$WORKER_TAILNET_IP" --key-out "$PRIVATE_OUTPUT_PATH"
   ```

   Use a new absolute output path writable only by the Core service account. Transfer the resulting credential privately. The coordinator stores a hash and restricts each credential to its enrolled peer. Use `titan-v10` as the worker name for the optional V10 desktop study client.
4. Open the EDGE Lab on the Core's Tailnet address, port 8767, at `/research-lab/edge`. Portfolio and verification state is in `/var/lib/ghost-research-lab-pi/`. The service journal is available through `journalctl -u ghost-edge-v10`.

Fresh installations start without a mature evidence cohort. A pre-existing private reference deployment may have more archived evidence and native workloads than a fresh public installation.

## Desktop workers

- The standard worker is installed with the HTTPS launcher plus `--desktop`. Pair it using [the existing installation guide](INSTALL.md). Its separately restricted SSH bridge supports the portable Research Lab stages.
- The Windows RTX worker has a [local setup and enrollment guide](../research-worker/windows-rtx/README.md).
- For the optional V10 CPU study client, copy `release-sidecars/edge-v10/intelligence_desktop.py` to the enrolled Linux peer. Set `GHOST_EDGE_HOST` to the Core's numeric Tailnet IPv4 address and run `python3 -B intelligence_desktop.py PRIVATE_TOKEN_FILE edge-thermal-relu-v1` as a restricted user. Use a private token file readable only by that service user. A process supervisor can restart it.
- The reference TITAN installation uses Maxwell-compatible native code and its existing governor, leases, checkpointing, and independent trajectory verification. Native assets in this source tree are intended for compatible custom deployments. No worker is needed for telemetry, production forecasting, or dashboard uptime.

## Android and Wear OS

The Preview 8 APKs are debug builds. Use a test device or emulator. Android rejects an in-place update when the installed certificate differs.

Install JDK 17, Android SDK Platform 35, NDK 27.2.12479018, and CMake 3.22.1 to build the apps from `companion/ghost-v10`:

```bash
./gradlew :phone-companion:assembleDebug :phone-companion:testDebugUnitTest \
  :shared-data:testDebugUnitTest :wear-app:assembleDebug
```

On Windows, use `gradlew.bat` with the same tasks. Build both modules under the same debug signing configuration for Data Layer pairing. APKs are under each module's `build/outputs/apk/debug/`.

Install the phone APK on the phone and the Wear OS APK on the watch. The GHOST pair shares the application ID `com.ghost.winter` and signer for Data Layer delivery. Updates to an existing GHOST installation must use its signing identity. Earlier public Java app builds use `com.ghost.tesla.mobile` and have their own settings.

1. Open GHOST on the phone and choose **Settings**, then **Connection settings**. Supply an HTTPS base URL or a numeric Tailnet IPv4 HTTP URL through the Android VPN. The guided Core install initially binds to loopback. Follow [private access setup](REMOTE_ACCESS.md) before trying the phone.
2. Press **Sync now** and inspect the connection status. For continuous background delivery, enable the bridge and review Android battery and notification settings.
3. Open GHOST on Wear OS. Add the tile from the system tile picker if desired. The watch uses snapshots from the phone and can request another sync. Its absence does not interrupt phone or Core operation.
4. For opt-in research, enter the optional numeric EDGE Tailnet IPv4 address. EDGE uses port 8767 there while the dashboard can keep its private HTTPS URL. Open **Compute Intelligence** and enroll the worker through the phone's research controls. Keep the VPN connected. Changing Core addresses clears old EDGE credentials; enroll against the new Core.

V10 reference hardware is a Galaxy S25 Ultra. The ARM backend performs ordinary fits. Adreno uses OpenGL ES compute. Hexagon inference uses LiteRT with the Qualcomm delegate, reusable fixed-shape graphs, and serialized context files tied to the model and device runtime. An accelerator can be numerically qualified while CPU remains faster end to end. Research does not override heat, battery, or background safety policies.

## Backup, rollback and troubleshooting

Keep a Core database backup, private configuration, and the versioned tarball before an upgrade. Follow [upgrade and rollback](INSTALL.md) for managed installs. Stop optional EDGE or desktop workers independently when diagnosing a problem. Preserve the research SQLite database when testing a different coordinator version. Use app upgrades with a matching signer if you need to preserve application data. Android normally prevents installing a lower version over a higher one. Review [troubleshooting](TROUBLESHOOTING.md) before reinstalling.

## Scientific evidence

The research planner uses matured, matched forecasts with measured endpoints. Experiments identify their domain, model, horizon, evidence, assigned backend, and verification method. The compute-time queue reports scarcity instead of inflating job counts. Historical corrections in this release remain exploratory. Reserved dates and prospective safeguards retain their original roles.
