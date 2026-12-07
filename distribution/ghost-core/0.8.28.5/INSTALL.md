# Install GHOST Core 0.8.28.5

Use a Raspberry Pi 5 with 64-bit Raspberry Pi OS Trixie or a compatible Debian 13 arm64 system. Run systemd with Python 3.13 available from APT. Installation requires at least 4 GB of installed RAM, 512 MiB of available RAM, and 4 GiB free on the filesystems that hold /opt and /var. You need sudo, curl, and internet access for the release and dependencies. SSD storage is suitable for long-running telemetry collection.

```bash
d=$(mktemp -d) && curl -q -fsSL --proto '=https' --proto-redir '=https' https://github.com/prokyle123/tesla-intelligence-core/releases/download/ghost-core-v0.8.28.5/install-ghost-core.sh -o "$d/install-ghost-core.sh" && bash "$d/install-ghost-core.sh"
```

The installer verifies the signed archive before extracting it, installs hash-locked ARM64 wheels, initializes SQLite, and starts the dashboard and scheduled services. Open **http://127.0.0.1:8766/** on the Pi. From another computer, connect through SSH and keep the tunnel open.

```sh
ssh -N -L 8766:127.0.0.1:8766 YOUR_USER@YOUR_PI
```

Open the same loopback dashboard address on your computer. The dashboard is intended for private local use.

## Tessie

The installer offers Tessie setup at the end. Enter your own Tessie API token at the hidden prompt and select the vehicle if Tessie returns more than one. Skip the prompt to start in local mode. To connect later, run `sudo /opt/ghost-tesla-ai/configure-tessie`. The collector starts after Tessie is configured. The daily trainer and forecasting models need eligible observations before they can evaluate or promote a model. Browser speech and built-in alerts are included. The standalone Pi package includes local research and can run on its CPU. Its optional desktop-worker capabilities need separate hardware and configuration.

## Optional HIVE

Local collection, forecasting and learning run with HIVE off. If you have a permanent HTTPS coordinator origin, run `sudo /opt/ghost-tesla-ai/configure-hive`, then open **http://127.0.0.1:8766/hive** to consent to pseudonymous monthly forecast counts and summed temperature errors. Publication of statistics from a single installation requires separate consent. Check enrollment, reporting and withdrawal on the same page. A coordinator outage leaves local functions available and pending enrollment retries on the HIVE timer.

## Verify release files

Use the assets attached to [GHOST Core 0.8.28.5](https://github.com/prokyle123/tesla-intelligence-core/releases/tag/ghost-core-v0.8.28.5). Obtain the Ed25519 public key from the release and compare its SHA-256 fingerprint with the independently trusted release announcement or repository README before running the commands below.

```sh
openssl pkey -pubin -in ghost-core-release-key.pem -outform DER | sha256sum
openssl pkeyutl -verify -pubin -inkey ghost-core-release-key.pem -rawin -in SHA256SUMS -sigfile SHA256SUMS.sig
sha256sum --strict --check SHA256SUMS
```

Download every file listed in SHA256SUMS for the last command. For a local copy of the signed archive and checksum files, run `bash install-ghost-core.sh --from-directory /path/to/assets`. This still installs system and Python dependencies from their normal package sources. For unattended local mode, pass `--noninteractive`.

## Reinstall, recover and uninstall

Rerun the same installation command to repair or reinstall the managed release. It keeps credentials and settings in `/etc/ghost-tesla-ai` and telemetry, research and trained models in `/var/lib/ghost-tesla-ai`. The installer detects older unmanaged deployments and leaves their files and services in place. Use a clean host for the standalone edition unless you have a migration procedure for the earlier deployment.

```sh
curl -fsS http://127.0.0.1:8766/api/health
systemctl status ghost-tesla-ai-web.service
systemctl list-timers 'ghost-*'
sudo journalctl -b -u ghost-tesla-ai-web.service -u ghost-tesla-ai-collector.service
sudo ls -t /var/log/ghost-core-*.log
```

If setup stops during dependency installation, check the latest log and run the same command again. If activation fails, the installer restores the preceding runtime when one is available. If power loss interrupts activation, rerun the same command to recover the pending transaction. A manually initiated rollback switches code and services to the previous managed slot and keeps the current database and models. Back up configuration and state separately before migrating data formats.

```sh
sudo /opt/ghost-core/maintenance rollback
sudo /opt/ghost-core/maintenance uninstall
```

Uninstall stops and removes the Core services, timers, and runtime. It retains your data, credentials, service identity and the maintenance marker for a future reinstall. If you want to withdraw previously contributed HIVE data, request withdrawal in the dashboard and verify completion before uninstalling.
