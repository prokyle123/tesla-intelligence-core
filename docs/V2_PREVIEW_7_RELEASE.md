# GHOST 2.0.0-preview.7 — December research candidate

**Pre-release source candidate. Not a stable production release.** The previously published signed GHOST Core 0.8.28.5 and V2 Preview 6 remain available. Do not upgrade a running founder deployment using this candidate. New installations need a separate supported arm64 systemd host.

## Included
- Conditional thermal recovery after recent driving, improved departure-time handling and related Winter Readiness source.
- Thermal digital-twin and telemetry registry source, including research UI assets.
- Current expanded neural search and TITAN revision 5 matched-cohort discovery in the existing portable EDGE and native research source paths.
- GENESIS scientific memory, reasoning, prospective and validation source; installing the Core copies these sources but does not automatically enable all GENESIS or native TITAN services.
- Current companion and Wear OS source changes, retaining public configurable connection settings and private VPN routing. No new signed APKs are claimed; use the existing compatible published pair until builds are independently accepted.
- Existing guided Core installer, upgrade/rollback tools and optional desktop worker installer. The desktop standard worker remains separate from the native experimental research code.

## Guided installation (candidate)
On a supported clean Linux host with systemd, a sudo-enabled user and a compatible Python environment, download the versioned launcher from the release and run it in an interactive terminal. The launcher verifies the selected tarball against the release SHA-256 list. Select telemetry source, authenticate locally, select the vehicle, and complete the guided setup. Keep dashboard access private. Optional EDGE setup follows `docs/GHOST_V10.md`. Use `docs/INSTALL.md` for the detailed walkthrough. Existing installations should not run this candidate as a production upgrade.

## Verification and limits
The private workbench verified 967 source-manifest entries, 31 additional assets and the native desktop package checksums. Fifteen focused synthetic thermal, digital-twin, historical-evidence and audit tests passed in an isolated review environment using the older portable base with the selected overlay. The publishing script repeats syntax, portable layout, privacy and isolated staging checks against the current public base; these are not clean-hardware acceptance. Flask-dependent tests, independent arm64 installation, upgrade/rollback, reboot, actual mobile builds/signing and native accelerator acceptance remain outstanding. Driver Briefing frontend and founder-only integrations are not packaged. No current private telemetry, runtime scientific reports, credentials, signing keys, founder APKs or owner-specific service units are included. Research does not automatically promote a production model.
