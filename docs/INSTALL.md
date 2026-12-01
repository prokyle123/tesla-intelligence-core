# Installation — guided V2 preview

**Fresh installation only.** This is the V2 preview development path, not an independently accepted stable ARM64 release or upgrade. Do not run it on an existing GHOST installation. Use a spare SD card, clean Pi or disposable Debian host.

## One command

Run as your ordinary sudo-enabled Linux user on 64-bit Raspberry Pi OS or Debian (systemd running):

```bash
bash <(curl -fsSL https://raw.githubusercontent.com/prokyle123/tesla-intelligence-core/main/install.sh)
```

The installer clones the current main branch, asks for a telemetry source (Tessie API or TeslaMate MQTT), securely prompts for source credentials, and offers an optional departure seed and historical backfill. Advanced EcoFlow, Starlink and Funnel options are opt-in. The default dashboard port is 8766; the system timezone is used. The standalone Pi preview is designed not to require manual service commands. If a health or service check fails, the installer exits with an error.

The installer sets up dependencies, Python environment, collection, web dashboard, learning timers, Research Lab archive and synchronization, verified memory, briefings and investigations. It waits for dashboard health and checks the new service/timer states. This checks startup, not validity of your API credentials or eventual forecast accuracy. Verify live source data on the dashboard after setup.

The core works without a language model or desktop GPU. Optional model weights/runtime are not included, and the desktop worker requires separate enrollment. The Research Lab dashboard is intentionally restricted to enrolled Tailscale peers; a plain LAN connection can use the core dashboard but does not expose the private Research Lab.

Existing code, data, config and selected service paths trigger a refusal rather than an automatic preview upgrade. A failed fresh installation may leave partial files; review service logs and use a clean test image rather than re-running over partial state. No independent bare-metal install or reboot acceptance is claimed.

## Stable v1

The stable release is still v1.0.0. To install the older public baseline, explicitly check out its tag (do not use the old remote bootstrap, which can follow main):

```bash
git clone --branch v1.0.0 --depth 1 https://github.com/prokyle123/tesla-intelligence-core.git tesla-core-v1
cd tesla-core-v1
bash install.sh
```

See the [v1 installation guide](https://github.com/prokyle123/tesla-intelligence-core/blob/v1.0.0/docs/INSTALL.md) and [released preview.2 notes](V2_PREVIEW_2_RELEASE.md).

## Testing and optional integration



Use a disposable system or a separate directory for the preview. Stable users can stay on v1.0.0. The preview's root systemd installer has not passed independent ARM64 clean-install and upgrade drills.

```bash
git clone --branch v2.0.0-preview.2 https://github.com/prokyle123/tesla-intelligence-core.git
cd tesla-intelligence-core
preview_root=$(mktemp -d)
bash install.sh --stage "$preview_root"
```

Staging copies source into a versioned directory and switches an atomic `current` link. It preserves the separate state directory. To stage another checkout using the same directory, run its updater with `--stage "$preview_root"`. Roll back with `python3 scripts/stage_release.py rollback "$preview_root"`. Staging leaves host services and vehicle credentials alone.

### Standalone Pi and optional research desktop

A blank `GHOST_RESEARCH_SSH` leaves the Pi archive, telemetry, scheduling, and forecasting local. On a disposable host using the systemd installer, store optional worker settings in `/etc/ghost-tesla-ai/research.env`. Set `GHOST_RESEARCH_SSH` to a dedicated SSH alias with a known host key and a research-only identity. Install the same checkout and a Python environment at the desktop service's working directory, then render `research-worker/systemd/ghost-research-worker.service.in` with the dedicated service account. Its worker uses the installed NVIDIA driver API. Running the Pi requires no CUDA device.

Configure the desktop account's OpenSSH key as a forced command with forwarding, agent forwarding, and TTY disabled. The command is `/opt/ghost-tesla-ai/venv/bin/python -B -m ghost_tesla_ai.research_lab.bridge`, with `PYTHONPATH=/opt/ghost-tesla-ai`; set the account's command environment in its root-managed launcher. Match the requested command `ghost-research-lab` on both hosts, or set the same `GHOST_WORKER_SSH_COMMAND` explicitly. Keep those SSH keys and settings local. The authenticated dashboard supports direct enrolled Tailnet peers and excludes Funnel and forwarded requests. Controls additionally require the local operator key configured at `/etc/ghost-research-lab/operator.key`.

Optional evidence services can be enabled on a disposable Pi with `sudo python3 scripts/install_optional_intelligence.py`. Keep a separately licensed local model and runtime outside the public tree. A missing model leaves guarded local evidence and numerical forecasts available.


## Guided v2.0.0-preview.4 installer

```bash
bash <(curl -fsSL https://raw.githubusercontent.com/prokyle123/tesla-intelligence-core/v2.0.0-preview.4/install.sh)
```

Run as a regular sudo-enabled user in a terminal. Choose Tessie or TeslaMate. Tessie requires your API token. TeslaMate requires its broker address and, if enabled, broker credentials. The installer verifies access, discovers vehicles and offers a menu when more than one is found. Token and broker password files are readable by the application service account and administrators. They are separate from the package.

The default installation uses the Pi only. Optional steps guide private Tailscale login and local Qwen setup. When pairing the desktop worker, use the same command on that desktop with `--desktop` appended. Compare the desktop fingerprint when the Pi asks. The optional desktop currently requires a working NVIDIA driver. There is no need to edit application configuration for the normal guided setup.

From a separately downloaded release checkout, use `bash update.sh` for a standard managed deployment. Custom unit overrides and unknown application versions cause the updater to stop before changing services. Keep the indicated root-owned backup. Use `bash update.sh --rollback` to restore the previous application and units while retaining current data. Use `bash uninstall.sh` to remove installed app code and units and preserve user state.

This build remains a prerelease. Keep production installations out of preview tests. See the [acceptance limitations](V2_PREVIEW_4_RELEASE.md#tesla-intelligence-core-v200-preview4).
