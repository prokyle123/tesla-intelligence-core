# Installation and operations

This guide describes the **2.0.0-preview.6** candidate. Use a disposable host for acceptance. The maintained deployment on the source host has custom configuration and a separate research stack.

## Guided setup

Use 64-bit Debian or Raspberry Pi OS with systemd and a sudo-enabled operator. Debian 13 ARM64 and Python 3.13 are the current isolated acceptance targets. AMD64 and other Debian-derived systems still require installation verification. Python dependency ranges are in [requirements.txt](../requirements.txt). The core uses CPU execution. A Tessie account with required API access and a token is needed for the complete live and historical pipeline.

1. After the release publishes, use the versioned command in the [README](../README.md). From an unpacked bundle you can also run `bash install.sh`. On a previously managed installation, use the update procedure below.
2. Choose a timezone and profile. Choose Tessie for live and historical telemetry, or TeslaMate MQTT for live telemetry.
3. Enter credentials at the hidden prompt. The installer verifies authentication and lists eligible vehicles before writing application files. Select the vehicle and history depth. The dashboards currently show temperatures in Fahrenheit with metric telemetry retained at rest.
4. Choose whether to query Open-Meteo using recent vehicle location. The dashboard listens at `http://127.0.0.1:8766`.
5. Wait for dashboard and service checks. A successful discovery does not guarantee fresh vehicle readings when the vehicle is asleep.

For Android access, follow [the private HTTPS setup](REMOTE_ACCESS.md#option-1-private-tailscale-access). For SSH access from a desktop, run `ssh -N -L 8766:127.0.0.1:8766 user@core-host` from a trusted client and open the loopback URL there. The forwarding SSH account is separate from the service account.

## Unattended setup

Run from a dedicated account with noninteractive sudo. To read the credential from a file, set its mode to `0600` and pass its path as `TIC_CREDENTIAL_FILE`. Use `TIC_SOURCE=tessie` for a Tessie token or `TIC_SOURCE=mqtt` for a TeslaMate broker password. For MQTT, configure `TIC_MQTT_HOST`, `TIC_MQTT_PORT`, `TIC_MQTT_USER`, and `TIC_MQTT_TLS` as needed. `TIC_VEHICLE` selects an exact discovered VIN or car ID when more than one is available. `TIC_TIMEZONE` and `TIC_EXPECTED_DEPARTURE` are optional. Weather lookups, enrollment, and initial historical backfill are opt-in through the interactive flow.

```bash
export TIC_SOURCE=tessie TIC_CREDENTIAL_FILE="$HOME/.config/tesla-core/tessie.token"
installer=$(curl -fsSL https://github.com/prokyle123/tesla-intelligence-core/releases/download/v2.0.0-preview.6/install-ghost.sh) && bash -c "$installer" install-ghost.sh --noninteractive
```

## Manual setup

Run from the root of the verified source bundle. These commands are for a fresh Debian-family host with systemd. Root owns application files and unit definitions. The `tesla-core` account owns runtime state and can read its credential files. Run the following through your administrator account.

```bash
sudo apt-get update
sudo apt-get install ca-certificates curl python3 python3-venv python3-pip \
  python3-numpy python3-sklearn python3-flask python3-paho-mqtt python3-joblib python3-torch \
  openssh-client iproute2
sudo useradd --system --user-group --home-dir /var/lib/ghost-tesla-ai \
  --shell /usr/sbin/nologin tesla-core
sudo install -d -m 0755 /opt/ghost-tesla-ai
sudo install -d -m 0750 -o root -g tesla-core /etc/ghost-tesla-ai
sudo install -d -m 0700 -o tesla-core -g tesla-core \
  /var/lib/ghost-tesla-ai /var/lib/ghost-tesla-ai/models /var/lib/ghost-tesla-ai/calibration
sudo cp -R ghost_tesla_ai web systemd scripts release-sidecars optional-intelligence \
  research-worker VERSION requirements.txt requirements-starlink.txt update.sh uninstall.sh \
  /opt/ghost-tesla-ai/
sudo python3 -m venv --system-site-packages /opt/ghost-tesla-ai/venv
sudo /opt/ghost-tesla-ai/venv/bin/python -m pip install -r requirements.txt
sudo install -m 0640 -o root -g tesla-core config/ghost.env.example /etc/ghost-tesla-ai/ghost.env
```

Enter the Tessie token using a hidden shell prompt. Keep the file outside the source checkout.

```bash
read -r -s -p 'Tessie token: ' token
printf '\n'
test -n "$token" &&
  printf '%s\n' "$token" |
  sudo -u root install -m 0640 -o root -g tesla-core /dev/stdin /etc/ghost-tesla-ai/tessie.token
unset token
sudoedit /etc/ghost-tesla-ai/ghost.env
```

Set `TESSIE_VIN` if the account has multiple vehicles. Set `TZ` to an IANA timezone and `EXPECTED_DEPARTURE` optionally to a local `HH:MM`. Set `WEATHER_ENABLED=true` to opt in to coordinate-based lookups. For TeslaMate set `SOURCE_MODE=mqtt`, `MQTT_HOST`, `MQTT_PORT`, `MQTT_USER`, `MQTT_TLS`, `MQTT_PASSWORD_FILE`, and `TESLAMATE_CAR_ID`. Save a broker password in its own root-owned file with group `tesla-core` and mode `0640`.

Initialize SQLite and load the units. The initial schema and supported migrations are implemented in the Python sources. Services expect the application and virtual environment at the documented locations.

```bash
cd /opt/ghost-tesla-ai
sudo -u tesla-core venv/bin/python -m ghost_tesla_ai.cli init-db
for template in systemd/templates/*.in; do
  name=$(basename "${template%.in}")
  sed -e 's/__GHOST_USER__/tesla-core/g' -e 's/__GHOST_GROUP__/tesla-core/g' "$template" |
    sudo tee "/etc/systemd/system/$name" >/dev/null
done
sudo systemctl daemon-reload
sudo systemctl enable --now ghost-tesla-ai-web.service ghost-tesla-ai-collector.service \
  ghost-tesla-ai-train.timer ghost-tesla-ai-intelligence.timer ghost-tesla-ai-neural.timer \
  ghost-tessie-history.timer ghost-preconditioning-shadow.timer \
  ghost-forecast-quality-v2.timer ghost-trip-quality-v32.timer ghost-trip-shadow.timer \
  ghost-research-lab-sync.timer ghost-research-lab-archive.timer ghost-research-lab-live.timer \
  ghost-thermal-range-recorder.timer ghost-thermal-shadow.timer ghost-v5-research.timer \
  ghost-optional-intelligence.service ghost-optional-memory.timer \
  ghost-optional-briefing.timer ghost-optional-patterns.timer
curl -fsS http://127.0.0.1:8766/api/health
sudo -u tesla-core venv/bin/python -m ghost_tesla_ai.cli status
```

## Optional inference and research

Install Ollama separately and keep it on loopback. Run `bash scripts/setup_optional.sh qwen` to choose a model based on memory and available disk space. For remote inference, provide an authenticated private path, such as SSH forwarding to a remote Ollama instance, then set the forwarded loopback URL and exact installed model in `/etc/ghost-tesla-ai/intelligence.env`. Keep the file root-only and restart the optional LLM service when changing it. Do not put the inference endpoint or Research Lab administration on the public internet.

On the core, run `bash scripts/pair_worker.sh pi`. On the Linux desktop, unpack the worker package and run `bash scripts/pair_worker.sh desktop`. Paste the core public key into the desktop prompt, then compare the desktop's ED25519 SHA-256 fingerprint at the core prompt. The worker key is restricted to the application exchange. Use a trusted private network with SSH access. The scheduler can serve CPU replay when CUDA is absent. The V7.1 deployment operated on a GTX TITAN X Maxwell, compute capability 5.2. The portable installer and other GPUs require fresh hardware acceptance. Preserve a compatible driver. The installer does not replace drivers.

On the desktop, `research-worker/lab/desktop_acceptance.py preflight` reports driver and device information. Run `research-worker/lab/particle_cuda.py` as the worker account for the bounded numerical comparison. A deferred lease, insufficient resources, or missing driver is not a CUDA pass. The standalone core can keep collecting and forecasting in all of those cases.

## Existing installations

- For a managed install, extract the new verified source into a separate directory and run `bash update.sh`. The updater preserves configuration, takes an SQLite online backup, switches source and units, applies supported schema migrations, and verifies health.
- Run `bash update.sh --rollback` from a retained bundle to restore the previous app and systemd unit definitions. The rollback keeps live data and credentials. The private pre-upgrade backup under `/var/backups/tesla-intelligence-core` is available for manual data recovery after stopping the GHOST services.
- For custom deployments, use their existing maintenance process. Copying a service template over a custom service can disrupt its dependencies.
- `bash uninstall.sh` stops and removes the managed app and units and preserves credentials, configuration, telemetry, models and backups. Removing a desktop worker is separate. Disable `tesla-intelligence-worker.service` and remove its dedicated worker key before deleting that worker's application files. Retain its state for replay continuity.

## Backup and restore

Managed upgrades back up SQLite through its online backup API. For a separate full backup, stop the core services and timers that write state and retain copies of the private configuration and data directories, including any sidecar databases and model files. Store those backups with restrictive permissions. To restore, stop the corresponding services and timers, restore from a mutually consistent backup, preserve ownership and file modes, and start the units again. Check the dashboard and journals before resuming learning. Keep the source bundle for the version that created the backup.

## Diagnosing failures

Use `systemctl --failed`, `systemctl list-timers 'ghost-*'`, and `sudo journalctl -u ghost-tesla-ai-web -u ghost-tesla-ai-collector -n 80`. Review provider authentication, vehicle sleep, cache freshness, and timer activity before debugging a missing forecast. Use the [troubleshooting guide](TROUBLESHOOTING.md) for detailed checks. Never include credentials, VINs, raw locations, model data, or buffers from the local database in issue reports.
