#!/usr/bin/env bash
set -Eeuo pipefail
umask 077

tag=v2.0.0-preview.8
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
for command in curl openssl python3 sha256sum; do
  command -v "$command" >/dev/null || { echo "Required bootstrap tool missing: $command" >&2; exit 1; }
done
cat > release-key.pem <<'KEY'
-----BEGIN PUBLIC KEY-----
MCowBQYDK2VwAyEAH5cqSaSnxmHLWnAZl7oc7ffK1UIj61u8JfYPHNdvMW8=
-----END PUBLIC KEY-----
KEY
fetch() {
  curl -q --fail --silent --show-error --location --proto '=https' --proto-redir '=https' \
    --connect-timeout 15 --max-time 180 --retry 3 "$base/$1" -o "$1"
}
fetch SHA256SUMS
fetch SHA256SUMS.sig
openssl pkeyutl -verify -pubin -inkey release-key.pem -rawin -in SHA256SUMS -sigfile SHA256SUMS.sig
fetch "$package"
awk -v name="$package" '
  $2 == name && length($1) == 64 && $1 ~ /^[0-9a-f]+$/ { print; count++ }
  END { if (count != 1) exit 1 }
' SHA256SUMS > selected.sha256
sha256sum --strict --check selected.sha256
python3 - "$package" <<'PY'
from pathlib import Path, PurePosixPath
import sys
import tarfile

package = sys.argv[1]
root = package.removesuffix(".tar.gz")
with tarfile.open(package, "r:gz") as archive:
    seen = set()
    for member in archive.getmembers():
        path = PurePosixPath(member.name)
        if (not path.parts or path.parts[0] != root or ".." in path.parts
                or "\\" in member.name or path in seen
                or not (member.isfile() or member.isdir())):
            raise SystemExit(f"Unexpected release archive entry: {member.name!r}")
        seen.add(path)
    archive.extractall(filter="data")
if Path(root, "VERSION").read_text().strip() != root.split("-v", 1)[-1]:
    raise SystemExit("Archive version differs from the release tag")
PY
source="${package%.tar.gz}"
if [[ "${1:-}" == --desktop ]]; then
  bash "$source/scripts/pair_worker.sh" desktop
else
  bash "$source/install.sh" "$@"
fi
