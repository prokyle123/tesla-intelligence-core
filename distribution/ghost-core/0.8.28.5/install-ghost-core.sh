#!/usr/bin/env bash
set +x
set -Eeuo pipefail
umask 077

version=0.8.28.5
base="https://github.com/prokyle123/tesla-intelligence-core/releases/download/ghost-core-v$version"
archive="GHOST-Core-$version-raspberry-pi-arm64.tar.gz"
fail() { printf 'GHOST Core: %s\n' "$*" >&2; exit 1; }

if [[ ${1:-} == --help ]]; then
    echo "Usage: $0 [--noninteractive] [--from-directory /path/to/signed/assets]"
    exit 0
fi
[[ $EUID == 0 ]] || exec sudo -- /bin/bash "$0" "$@"
noninteractive=no
local_assets=
while (($#)); do
    case "$1" in
        --noninteractive) noninteractive=yes; shift ;;
        --from-directory)
            (($# > 1)) || fail "Specify a directory containing the signed release assets."
            local_assets=$(realpath -e -- "$2"); shift 2 ;;
        *) fail "Unknown option. Run with --help." ;;
    esac
done
[[ $noninteractive == yes || -t 0 ]] || fail "Use a terminal or pass --noninteractive."
. /etc/os-release
[[ ${ID:-} == debian || ${ID:-} == raspbian ]] || fail "Debian 13 or 64-bit Raspberry Pi OS Trixie is required."
[[ ${VERSION_CODENAME:-} == trixie && $(uname -m) == aarch64 && $(dpkg --print-architecture) == arm64 ]] ||
    fail "A 64-bit ARM system running Trixie is required."
[[ $(cat /proc/1/comm) == systemd && -S /run/systemd/private ]] || fail "Boot this system with systemd first."
awk '/^MemTotal:/{total=$2} /^MemAvailable:/{avail=$2} END{exit !(total>=3500000 && avail>=524288)}' /proc/meminfo ||
    fail "At least 4 GB of installed RAM and 512 MiB of available RAM are required."
for location in /opt /var /var/tmp; do
    [[ $(df -Pk "$location" | awk 'END {print $4}') -ge 4194304 ]] ||
        fail "At least 4 GiB of free space is required on the filesystems for /opt and /var."
done
printf 'GHOST Core %s on %s (arm64)\n' "$version" "$PRETTY_NAME"
awk '/^MemTotal:|^MemAvailable:/{printf "%s %d MiB\n",$1,$2/1024}' /proc/meminfo
df -h /opt /var

[[ -z "$local_assets" ]] || [[ -d "$local_assets" ]] || fail "The signed asset directory does not exist."
scratch=$(mktemp -d /var/tmp/ghost-core-download.XXXXXXXX)
trap 'rm -rf -- "$scratch"' EXIT
if ! command -v openssl >/dev/null || { [[ -z "$local_assets" ]] && ! command -v curl >/dev/null; }; then
    apt-get -o Acquire::Retries=3 update &&
        DEBIAN_FRONTEND=noninteractive apt-get -y --no-install-recommends install ca-certificates curl openssl ||
        fail "Could not install download and verification tools. Check APT and rerun."
fi
cat >"$scratch/key.pem" <<'KEY'
-----BEGIN PUBLIC KEY-----
MCowBQYDK2VwAyEA+lwvLYRffXHu8YpYZsZCOs6Z7i4rVUPEOqGNxYs988g=
-----END PUBLIC KEY-----
KEY
fetch() {
    if [[ -n "$local_assets" ]]; then
        cp -- "$local_assets/$1" "$scratch/$1"
    else
        curl -q --fail --silent --show-error --location --proto '=https' --proto-redir '=https' \
            --connect-timeout 15 --max-time 180 --retry 3 --output "$scratch/$1" "$base/$1"
    fi
}
for asset in SHA256SUMS SHA256SUMS.sig "$archive"; do
    fetch "$asset" || fail "Could not retrieve $asset from the versioned release."
done
(
    cd "$scratch" &&
    openssl pkeyutl -verify -pubin -inkey key.pem -rawin -in SHA256SUMS -sigfile SHA256SUMS.sig &&
    awk -v archive="$archive" '$2==archive && length($1)==64 && $1 !~ /[^0-9a-f]/{print; count++} END{exit count!=1}' SHA256SUMS >archive.sha256 &&
    sha256sum --strict --check archive.sha256
) || fail "Release signature or archive checksum failed. No package files were installed."
tar -xmzf "$scratch/$archive" --no-same-owner --no-same-permissions -C "$scratch"
cd "$scratch/GHOST-Core-$version"
[[ $(cat core/VERSION) == "$version" ]] || fail "The signed archive has an unexpected version."
if [[ $noninteractive == yes ]]; then bash install.sh --noninteractive; else bash install.sh; fi
