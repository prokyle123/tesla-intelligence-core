# Tesla Intelligence Core v2.0.0-preview.4

**Guided Installer** · public prerelease

Run from an interactive terminal on a disposable 64-bit Debian or Raspberry Pi OS system:

```bash
bash <(curl -fsSL https://raw.githubusercontent.com/prokyle123/tesla-intelligence-core/v2.0.0-preview.4/install.sh)
```

The installer tests Tessie or TeslaMate credentials, discovers readable vehicles, and asks which vehicle to use when multiple are found. It installs the standalone Pi application, dashboards, learning services, evidence briefings and Research Lab. Optional prompts cover private Tailscale access, local Qwen through Ollama and desktop worker pairing with a pinned SSH host key.

The managed updater preserves configuration and credentials in place. It snapshots the SQLite database, backs up code and units, and restores the prior application after a failed health check. Standard units and an existing Python environment are required. The uninstaller keeps user state. See [installation and recovery](INSTALL.md).

The candidate's Debian acceptance workflow uses disposable systemd guests, synthetic vehicles, an HTTPS Tessie fixture and a real MQTT broker. It exercises the terminal bootstrap, credential modes, service startup, container restart, and update/rollback. Its SSH pairing check uses a GPU inventory fixture and carries no claim of CUDA execution. Bare-metal Raspberry Pi OS ARM64 installation and reboot, real accounts and vehicle discovery, hardware CUDA, local inference under load, interactive Tailnet sign-in, and a true v1 bare-metal migration still require sign-off. The stable release remains v1.0.0.

Forecasting and experimental model promotion policy remain unchanged.
