#!/usr/bin/env bash
set -Eeuo pipefail

root="$(cd "$(dirname "$0")/.." && pwd)"
out="$(realpath -m "${1:?Usage: build-release.sh NEW_ARTIFACT_DIRECTORY}")"
cd "$root"
[[ -z "$(git status --porcelain)" ]] || { echo 'Commit the reviewed source before packaging.' >&2; exit 1; }
version="$(git show HEAD:VERSION)"
grep -Fxq "tag=v$version" scripts/fetch-release.sh || { echo 'Bootstrap tag differs from VERSION.' >&2; exit 1; }
mkdir "$out"
core="ghost-tesla-core-v$version"
worker="ghost-tesla-worker-v$version"
git archive --format=tar --prefix="$core/" HEAD |
  gzip -n -9 > "$out/$core.tar.gz"
git archive --format=tar --prefix="$worker/" HEAD \
  LICENSE VERSION docs/INSTALL.md docs/THIRD_PARTY_NOTICES.md \
  research-worker scripts/pair_worker.sh |
  gzip -n -9 > "$out/$worker.tar.gz"

git show HEAD:scripts/fetch-release.sh > "$out/install-ghost.sh"
git show HEAD:docs/V2_PREVIEW_6_RELEASE.md > "$out/RELEASE-NOTES.md"
cd "$out"
sha256sum "$core.tar.gz" "$worker.tar.gz" install-ghost.sh RELEASE-NOTES.md > SHA256SUMS
sha256sum --strict --check SHA256SUMS
