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
  LICENSE VERSION docs/INSTALL.md docs/GHOST_V10.md docs/THIRD_PARTY_NOTICES.md \
  research-worker scripts/pair_worker.sh |
  gzip -n -9 > "$out/$worker.tar.gz"

git show HEAD:scripts/fetch-release.sh > "$out/install-ghost.sh"
preview="${version##*.}"
git show "HEAD:docs/V2_PREVIEW_${preview}_RELEASE.md" > "$out/RELEASE-NOTES.md"
cd "$out"
if [[ -n "${GHOST_RELEASE_SIGNING_KEY:-}" ]]; then
  openssl pkey -in "$GHOST_RELEASE_SIGNING_KEY" -pubout -out ghost-release-key.pem
  sed -n '/^-----BEGIN PUBLIC KEY-----$/,/^-----END PUBLIC KEY-----$/p' install-ghost.sh | cmp - ghost-release-key.pem
  sha256sum "$core.tar.gz" "$worker.tar.gz" install-ghost.sh RELEASE-NOTES.md ghost-release-key.pem > SHA256SUMS
  openssl pkeyutl -sign -inkey "$GHOST_RELEASE_SIGNING_KEY" -rawin -in SHA256SUMS -out SHA256SUMS.sig
  openssl pkeyutl -verify -pubin -inkey ghost-release-key.pem -rawin -in SHA256SUMS -sigfile SHA256SUMS.sig
else
  sha256sum "$core.tar.gz" "$worker.tar.gz" install-ghost.sh RELEASE-NOTES.md > SHA256SUMS
  echo 'Development packages only. Set GHOST_RELEASE_SIGNING_KEY for a downloadable signed release.' >&2
fi
sha256sum --strict --check SHA256SUMS
