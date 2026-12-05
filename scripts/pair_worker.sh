#!/usr/bin/env bash
set -Eeuo pipefail
umask 077
root="$(cd "$(dirname "$0")/.." && pwd)"
fail() { echo "$*" >&2; exit 1; }
worker_root=/opt/tesla-intelligence-worker
worker_user=tesla-research
unit=tesla-intelligence-worker.service
work="$(mktemp -d)"
trap 'rm -rf -- "$work"' EXIT

case "${1:-}" in
  desktop)
    [[ $EUID != 0 && -t 0 ]] || fail "Run in a terminal as a sudo-enabled desktop user."

    sudo -v
    sudo test ! -e "$worker_root" || fail "A worker is already installed at $worker_root."
    sudo test ! -e "/etc/systemd/system/$unit" || fail "The worker service exists already."
    getent passwd "$worker_user" >/dev/null && fail "The dedicated worker account already exists."
    read -r -p 'Paste the Pi pairing public key: ' key
    [[ "$key" =~ ^ssh-ed25519[[:space:]][A-Za-z0-9+/=]+$ ]] || fail "Expected the public key printed by the Pi pairing prompt."
    printf '%s\n' "$key" >"$work/key"
    ssh-keygen -lf "$work/key" >/dev/null || fail "The public key is invalid."
    sudo apt-get update -y
    sudo apt-get install -y openssh-server python3 python3-numpy
    sudo useradd --system --user-group --create-home --home-dir /var/lib/tesla-research --shell /bin/sh "$worker_user"
    sudo install -d -m 0755 "$worker_root"
    sudo cp -a "$root/research-worker" "$worker_root/"
    sudo chown -R root:root "$worker_root"
    sudo chmod -R a+rX "$worker_root"
    printf '%s\n' '#!/bin/sh' "cd $worker_root" "export PYTHONPATH=$worker_root/research-worker/lab" 'exec /usr/bin/timeout -k 3 65 /usr/bin/python3 -B -m bridge' >"$work/bridge"
    sudo install -m 0755 "$work/bridge" "$worker_root/bridge"
    sudo install -d -m 0700 -o "$worker_user" -g "$worker_user" /var/lib/tesla-research/.ssh
    printf 'restrict,command="%s/bridge" %s\n' "$worker_root" "$key" >"$work/authorized_keys"
    sudo install -m 0600 -o "$worker_user" -g "$worker_user" "$work/authorized_keys" /var/lib/tesla-research/.ssh/authorized_keys
    sed -e 's|/opt/ghost-tesla-ai/venv/bin/python|/usr/bin/python3|g' \
        -e "s|/opt/ghost-tesla-ai|$worker_root|g" \
        -e "s|__GHOST_USER__|$worker_user|g" \
        -e "/^WorkingDirectory=/a Environment=PYTHONPATH=$worker_root" \
        "$root/research-worker/systemd/ghost-research-worker.service.in" >"$work/unit"
    sudo install -m 0644 "$work/unit" "/etc/systemd/system/$unit"
    sudo systemctl daemon-reload
    sudo systemctl enable --now ssh.service "$unit"
    sudo systemctl is-active --quiet "$unit"
    if command -v nvidia-smi >/dev/null; then
      sudo -u "$worker_user" /usr/bin/python3 "$worker_root/research-worker/lab/desktop_acceptance.py" preflight &&
        sudo -u "$worker_user" /usr/bin/python3 "$worker_root/research-worker/lab/particle_cuda.py" ||
        echo "CUDA acceptance did not pass. Check the worker journal before enabling CUDA jobs."
    else
      echo "CUDA is unavailable. The worker supports CPU replay; CUDA-only jobs wait."
    fi
    echo 'Return to the Pi and enter this desktop address and fingerprint.'
    hostname -I
    ssh-keygen -lf /etc/ssh/ssh_host_ed25519_key.pub
    ;;
  pi)
    [[ $EUID != 0 && -t 0 ]] || fail "Run the Pi pairing prompt in a terminal as a sudo-enabled operator."
    conf=/etc/ghost-tesla-ai
    pair=/var/lib/ghost-tesla-ai/worker-ssh
    service_user="$(sudo systemctl show ghost-tesla-ai-web.service -p User --value)"
    [[ "$service_user" =~ ^[a-z_][a-z0-9_-]*$ && "$service_user" != root ]] || fail "Install core before enrolling a desktop."
    service_group="$(id -gn "$service_user")"
    sudo test ! -e "$conf/research.env" || fail "Existing research configuration was preserved."
    sudo apt-get install -y openssh-client
    ssh-keygen -q -t ed25519 -N '' -C tesla-research -f "$work/identity"
    echo "On your desktop, run the same one-command installer with --desktop. Paste this public key when asked:"
    cut -d ' ' -f 1,2 "$work/identity.pub"
    read -r -p 'Desktop hostname or IP: ' host
    [[ "$host" =~ ^[A-Za-z0-9][A-Za-z0-9.:_-]{0,252}$ ]] || fail "Invalid desktop address."
    read -r -p 'Desktop SHA256 fingerprint shown in its terminal: ' expected
    [[ "$expected" =~ ^SHA256:[A-Za-z0-9+/]{43}$ ]] || fail "Enter the full SHA256 fingerprint."
    ssh-keyscan -T 5 -t ed25519 "$host" >"$work/scanned" 2>/dev/null
    awk '$2 == "ssh-ed25519" {print $2, $3}' "$work/scanned" | sort -u >"$work/host-keys"
    [[ $(wc -l <"$work/host-keys") -eq 1 ]] || fail "Expected one distinct desktop ED25519 host key."
    [[ "$(ssh-keygen -lf "$work/host-keys" | awk '{print $2}')" == "$expected" ]] || fail "Fingerprint mismatch. Pairing stopped."
    printf 'tesla-research-peer %s\n' "$(cat "$work/host-keys")" >"$work/known_hosts"
    probe() {
      printf '%s\n' '{"operation":"research-lab-v1","rows":[],"pending":[],"commands":[]}' |
        ssh -F "$1" tesla-desktop ghost-research-lab |
        /usr/bin/python3 -c 'import json,sys; assert json.load(sys.stdin)["operation"]=="research-lab-v1"'
    }
    config() {
      cat <<EOF
Host tesla-desktop
    HostName $host
    User $worker_user
    IdentityFile $1/identity
    UserKnownHostsFile $1/known_hosts
    HostKeyAlias tesla-research-peer
    HostKeyAlgorithms ssh-ed25519
    IdentitiesOnly yes
    BatchMode yes
    StrictHostKeyChecking yes
    ConnectTimeout 5
EOF
    }
    config "$work" >"$work/config"
    probe "$work/config" || fail "The desktop did not accept the restricted research handshake."
    sudo install -d -m 0700 -o "$service_user" -g "$service_group" "$pair"
    sudo install -m 0600 -o "$service_user" -g "$service_group" "$work/identity" "$work/known_hosts" "$pair/"
    config "$pair" >"$work/config"
    sudo install -m 0600 -o "$service_user" -g "$service_group" "$work/config" "$pair/config"
    printf 'GHOST_RESEARCH_SSH=tesla-desktop\nGHOST_RESEARCH_SSH_CONFIG=%s/config\n' "$pair" >"$work/env"
    sudo install -m 0600 -o root -g root "$work/env" "$conf/research.env"
    sudo systemctl start ghost-research-lab-sync.service
    echo 'Desktop paired. The Pi continues to operate if it goes offline.'
    ;;
  *) fail 'Usage: pair_worker.sh pi|desktop' ;;
esac
