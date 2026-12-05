#!/usr/bin/env bash
set -Eeuo pipefail
ROOT="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
case "${1:-}" in
  --stage) exec bash "$ROOT/install.sh" "$@" ;;
  --rollback) exec sudo /usr/bin/python3 "$ROOT/scripts/manage_release.py" rollback ;;
  '') exec sudo /usr/bin/python3 "$ROOT/scripts/manage_release.py" upgrade --source "$ROOT" ;;
  *) echo 'Usage: update.sh [--stage DIRECTORY | --rollback]' >&2; exit 2 ;;
esac
