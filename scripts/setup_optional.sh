#!/usr/bin/env bash
set -Eeuo pipefail
umask 077
work="$(mktemp -d)"
trap 'rm -rf -- "$work"' EXIT

case "${1:-}" in
  tailscale)
    if ! command -v tailscale >/dev/null; then
      curl -fLsS --proto '=https' https://tailscale.com/install.sh -o "$work/install.sh"
      sh "$work/install.sh"
    fi
    if ! tailscale ip -4 >/dev/null 2>&1; then
      sudo tailscale up --timeout=3m
    fi
    echo "Private dashboard: http://$(tailscale ip -4):8766"
    ;;
  qwen)
    ram_kib="$(awk '/^MemTotal:/ {print $2; exit}' /proc/meminfo)"
    free_kib="$(df -Pk /var/lib | awk 'END {print $4}')"
    if (( ram_kib < 3900000 || free_kib < 5000000 )); then
      echo "Optional inference needs about 4 GB RAM and at least 5 GB free. Evidence briefings remain enabled." >&2
      exit 1
    fi
    model=qwen2.5:0.5b
    if (( ram_kib >= 7500000 )); then model=qwen2.5:1.5b; fi
    echo "Selected $model for this host. Ollama stores the model locally."
    if ! command -v ollama >/dev/null; then
      echo "Install and start Ollama separately, then repeat this command. Evidence briefings are available." >&2
      exit 1
    fi
    OLLAMA_HOST=127.0.0.1:11434 ollama pull "$model"
    config=/etc/ghost-tesla-ai/intelligence.env
    if sudo test -e "$config"; then
      echo "An optional inference configuration already exists. It was preserved." >&2
      exit 1
    fi
    printf 'GHOST_OLLAMA_URL=http://127.0.0.1:11434\nGHOST_OLLAMA_MODEL=%s\n' "$model" >"$work/env"
    sudo install -m 0600 -o root -g root "$work/env" "$config"
    sudo systemctl start ghost-optional-llm.service
    sudo systemctl is-active --quiet ghost-optional-llm.service
    sudo systemctl enable ghost-optional-llm.service
    ;;
  *)
    echo "Usage: setup_optional.sh tailscale|qwen" >&2
    exit 2
    ;;
esac
