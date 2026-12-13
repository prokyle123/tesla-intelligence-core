#!/usr/bin/env bash
set -Eeuo pipefail
if [[ "$EUID" -eq 0 ]]; then SUDO=""; else SUDO=sudo; fi
read -r -p 'Remove app and services while keeping credentials, history and models? [y/N] ' answer
[[ "$answer" =~ ^[Yy]$ ]] || exit 0
units=(ghost-tesla-ai-web.service ghost-tesla-ai-collector.service ghost-tesla-ai-train.timer ghost-tesla-ai-intelligence.timer ghost-tesla-ai-neural.timer ghost-tesla-ai-funnel-gateway.service ghost-tesla-ai-bootstrap.service ghost-forecast-quality-v2.timer ghost-trip-quality-v32.timer ghost-trip-shadow.timer ghost-research-lab-sync.timer ghost-research-lab-live.timer ghost-research-lab-archive.timer ghost-thermal-range-recorder.timer ghost-thermal-shadow.timer ghost-v5-research.timer ghost-tessie-history.timer ghost-preconditioning-shadow.timer ghost-optional-intelligence.service ghost-optional-llm.service ghost-optional-memory.timer ghost-optional-briefing.timer ghost-optional-patterns.timer)
units+=(ghost-winter-score-sampler.timer ghost-winter-score-sampler.service)
for unit in "${units[@]}"; do $SUDO systemctl disable --now "$unit" 2>/dev/null || true; done
for unit in "${units[@]}"; do
  $SUDO rm -f -- "/etc/systemd/system/$unit"
  if [[ "$unit" == *.timer ]]; then $SUDO rm -f -- "/etc/systemd/system/${unit%.timer}.service"; fi
done
$SUDO systemctl daemon-reload
$SUDO rm -rf -- /opt/ghost-tesla-ai
$SUDO rm -f -- /usr/local/bin/ghost-ai
echo 'Removed application files and units. Configuration, credentials, history, and models remain on disk.'
