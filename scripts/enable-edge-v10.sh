#!/usr/bin/env bash
set -Eeuo pipefail

root=/opt/ghost-tesla-ai
state=/var/lib/ghost-research-lab-pi
program="$root/release-sidecars/edge-v10/edge.py"
unit=ghost-edge-v10.service
[[ $EUID == 0 ]] || { echo "Run with sudo after installing the Core." >&2; exit 1; }
[[ -f "$program" ]] || { echo "Install the preview.6 Core first." >&2; exit 1; }
[[ "$(systemctl show --property=LoadState --value ghost-edge.service)" == not-found ]] ||
  { echo "An independent EDGE installation already exists. Keep it or migrate explicitly." >&2; exit 1; }
if pgrep -f '[/]edge.py.*--bind' >/dev/null && ! systemctl is-active --quiet "$unit"; then
  echo "An EDGE coordinator is already running. Leave it in place." >&2
  exit 1
fi
command -v tailscale >/dev/null || { echo "Install and enroll Tailscale first." >&2; exit 1; }
bind="$(tailscale ip -4)"
user="$(systemctl show --value -p User ghost-tesla-ai-web.service)"
[[ $user =~ ^[a-z_][a-z0-9_-]*$ ]] || { echo "Unable to resolve Core service user." >&2; exit 1; }
group="$(id -gn "$user")"
"$root/venv/bin/python" -c 'from ipaddress import IPv4Address,IPv4Network; import sys; assert IPv4Address(sys.argv[1]) in IPv4Network((0x64400000,10)); import waitress' "$bind"
install -d -m 0750 -o "$user" -g "$group" "$state"
runuser -u "$user" -- env "PYTHONPATH=$root" "$root/venv/bin/python" -B -c '
from pathlib import Path
from ghost_tesla_ai.research_lab import pi_archive
with pi_archive.connect(Path("/var/lib/ghost-research-lab-pi")):
    pass
'
stage="$(mktemp)"
trap 'rm -f -- "$stage"' EXIT
cat >"$stage" <<UNIT
[Unit]
Description=Tesla Intelligence Core EDGE V10 research coordinator
After=tailscaled.service ghost-tesla-ai-web.service
Wants=tailscaled.service

[Service]
Type=simple
User=$user
Group=$group
WorkingDirectory=$root/release-sidecars/edge-v10
Environment=PYTHONPATH=$root
Environment=PYTHONUNBUFFERED=1
ExecStart=$root/venv/bin/python -B $program --bind $bind
Restart=on-failure
RestartSec=10
UMask=0077
NoNewPrivileges=yes
PrivateTmp=yes

[Install]
WantedBy=multi-user.target
UNIT
dest="/etc/systemd/system/$unit"
if [[ -e "$dest" ]] && ! cmp -s "$stage" "$dest"; then
  echo "An existing $unit differs. Review it before changing the EDGE binding." >&2
  exit 1
fi
install -m 0644 "$stage" "$dest"
systemctl daemon-reload
systemctl enable --now "$unit"
for ((i=0;i<25;i++)); do
  if ss -H -ltn "sport = :8767" | grep -Fq "$bind:8767" && systemctl is-active --quiet "$unit"; then
    echo "EDGE is listening on the Core Tailnet address at port 8767."
    exit 0
  fi
  sleep 1
done
echo "EDGE listener not ready. Check journalctl -u $unit." >&2
exit 1
