#!/usr/bin/env bash
set -Eeuo pipefail
umask 077

tag=v2.0.0-preview.5
base="https://github.com/prokyle123/tesla-intelligence-core/releases/download/$tag"
if (( $# > 1 )); then
  echo 'Usage: install-ghost.sh [--desktop | --noninteractive]' >&2
  exit 2
fi
case "${1:-}" in
  ''|--noninteractive) package="ghost-tesla-core-$tag.tar.gz" ;;
  --desktop) package="ghost-tesla-worker-$tag.tar.gz" ;;
  *) echo 'Usage: install-ghost.sh [--desktop | --noninteractive]' >&2; exit 2 ;;
esac

work="$(mktemp -d)"
trap 'rm -rf -- "$work"' EXIT
cd "$work"
curl --fail --silent --show-error --location --proto '=https' --proto-redir '=https' \
  "$base/SHA256SUMS" -o SHA256SUMS
curl --fail --silent --show-error --location --proto '=https' --proto-redir '=https' \
  "$base/$package" -o "$package"
awk -v name="$package" '
  $2 == name && length($1) == 64 && $1 ~ /^[0-9a-f]+$/ { print; count++ }
  END { if (count != 1) exit 1 }
' SHA256SUMS > selected.sha256
sha256sum --strict --check selected.sha256
mkdir source
tar -xzf "$package" --no-same-owner --no-same-permissions --strip-components=1 -C source
if [[ "${1:-}" == --desktop ]]; then
  bash source/scripts/pair_worker.sh desktop
else
  bash source/install.sh "$@"
fi
