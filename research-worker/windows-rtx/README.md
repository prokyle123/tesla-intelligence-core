# Windows RTX EDGE worker

This optional worker runs scoped desktop residual studies on an RTX 3070 with CUDA. The Pi schedules tasks and checks results. On battery, at the active GPU temperature limit, or under resource pressure, the worker pauses new computation.

1. Install GHOST Core and enable the optional EDGE coordinator on the Pi. Follow the [EDGE setup](../../docs/GHOST_V10.md#enable-edge).
2. Enroll an identifier starting with `rtx-laptop-` against the worker's numeric Tailscale IPv4 address. Store the generated key temporarily in a private file. Transfer it through your private connection.
3. Install a compatible NVIDIA driver, Python 3.12 and Tailscale on the Windows worker. Run `./Install-GHOST-RTX.ps1 -Pi $PiAddress -Worker rtx-laptop-research -EnrollmentKeyFile $PrivateKeyPath` using your configured Pi address and key path.
4. Open the installed menu and choose a power profile after the CUDA parity check passes.

The Windows setup installs its dependencies from PyTorch's CUDA wheel index. The worker archive contains project source and setup scripts. NVIDIA drivers and CUDA libraries are supplied by their respective distributors. This Windows worker uses Windows power and locking APIs. The separate Linux CUDA research implementations are under `native-v10` and `v5`.
