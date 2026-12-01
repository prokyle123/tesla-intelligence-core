# Roadmap

Tesla Intelligence Core is an experimental enthusiast project. This roadmap describes useful directions, not guaranteed dates or commitments.

## Near-term

- Expand compatibility reports across Model S / 3 / X / Y.
- Improve telemetry normalization differences between Tessie and TeslaMate.
- Keep improving the fresh-install experience.
- Add more synthetic/redacted test fixtures.
- Improve Truth Lab visibility and model-audit summaries.
- Improve dashboard behavior on phones and in-car browsers.
- Continue refining thermal / charging evidence quality.
- Document more real-world slow-charging and cold-weather cases.

## Model / intelligence work

- Continue evaluating temporal model generations.
- Improve challenger vs production comparisons.
- Expand explainability around why forecasts move.
- Track calibration / uncertainty as more truth data accumulates.
- Continue separating "routine schedule quality" from "next-trip confidence".
- Improve sparse-data behavior for new installs.

## Community-driven work

The most valuable outside contributions are likely to be:

- compatibility reports from different Tesla models and years;
- field behavior from colder/warmer climates;
- TeslaMate signal mapping differences;
- charging setups beyond Level 1;
- performance observations on Pi 4 / Pi 5 / other ARM systems;
- redacted telemetry edge cases.

See [CONTRIBUTING.md](CONTRIBUTING.md) and [docs/COMPATIBILITY.md](docs/COMPATIBILITY.md).

### v2 integration preview follow-through

- Verify clean ARM64 systemd installation, reboot recovery, and rollback on a disposable Pi.
- Measure matched, nonoverlapping prospective outcomes for frozen thermal challengers.
- Confirm optional inference runtime compatibility and fallback before marking the integrated release stable.
