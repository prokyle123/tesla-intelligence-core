#!/usr/bin/env bash
set -Eeuo pipefail
source_mode="$1"
case "$source_mode" in tessie|mqtt) ;; *) exit 2;; esac
name="tic-installed-$source_mode-$$"
image=ghost-release-acceptance-local
assets_parent="$(mktemp -d)"
cleanup() {
  docker rm -f "$name" >/dev/null 2>&1 || true
  rm -rf -- "$assets_parent"
}
trap cleanup EXIT
bash scripts/build-release.sh "$assets_parent/assets"
release_path="/tesla-intelligence-core/releases/download/v$(cat VERSION)"
docker build -t "$image" -f tests/installer/Dockerfile .
docker run -d --name "$name" --privileged --cgroupns=private \
  --tmpfs /run --tmpfs /run/lock "$image"
for _ in {1..30}; do
  if docker exec "$name" test -S /run/systemd/private; then break; fi
  sleep 1
done
docker exec "$name" sh -c 'test "$(systemctl is-system-running --wait)" = running || test "$(systemctl is-system-running)" = degraded'
docker exec "$name" mkdir -p /opt/tic-fixture
git archive HEAD | docker exec -i "$name" tar -x -C /opt/tic-fixture
docker exec "$name" systemctl start ssh.service
docker exec "$name" mkdir -p "/opt/release/prokyle123$release_path"
tar -C "$assets_parent/assets" -cf - . |
  docker exec -i "$name" tar -xf - -C "/opt/release/prokyle123$release_path"
docker exec "$name" bash -euc '
cert=/usr/local/share/ca-certificates/release-fixture.crt
openssl req -x509 -newkey rsa:2048 -nodes -keyout /tmp/release-fixture.key \
  -out "$cert" -days 1 -subj /CN=github.com -addext subjectAltName=DNS:github.com >/dev/null 2>&1
update-ca-certificates
printf "127.0.0.2 github.com\n" >>/etc/hosts
'
docker exec -d "$name" python3 /opt/tic-fixture/tests/installer/release_fixture.py \
  /usr/local/share/ca-certificates/release-fixture.crt /tmp/release-fixture.key /opt/release
release_url="https://github.com/prokyle123$release_path/install-ghost.sh"
for _ in {1..20}; do
  if docker exec "$name" curl -fsS --max-time 2 "$release_url" -o /dev/null; then break; fi
  sleep 1
done
if [[ -e "$assets_parent/assets/SHA256SUMS.sig" ]]; then
  docker exec "$name" bash -euc '
    cd "$1"
    mv SHA256SUMS.sig original-signature
    trap "mv -f original-signature SHA256SUMS.sig" EXIT
    printf "corrupt signature\n" > SHA256SUMS.sig
    curl -fsS "$2" -o /tmp/ghost-test-bootstrap.sh
    if bash /tmp/ghost-test-bootstrap.sh --noninteractive; then
      echo "Installer accepted an invalid signature" >&2
      exit 1
    fi
    test ! -e /opt/ghost-tesla-ai/VERSION
  ' _ "/opt/release/prokyle123$release_path" "$release_url"
fi
if [[ "$source_mode" == tessie ]]; then
  docker exec "$name" bash -euc '
  cert=/usr/local/share/ca-certificates/tic-fixture.crt
  openssl req -x509 -newkey rsa:2048 -nodes -keyout /tmp/tessie-fixture.key -out "$cert" -days 1     -subj /CN=api.tessie.com -addext subjectAltName=DNS:api.tessie.com >/dev/null 2>&1
  update-ca-certificates
  printf "127.0.0.1 api.tessie.com\n" >>/etc/hosts'
  docker exec -d "$name" python3 /opt/tic-fixture/tests/installer/tessie_fixture.py /usr/local/share/ca-certificates/tic-fixture.crt /tmp/tessie-fixture.key
else
  docker exec "$name" bash -euc '
  mosquitto_passwd -b -c /etc/mosquitto/fixture.passwd fixture fixture-pw
  chown mosquitto /etc/mosquitto/fixture.passwd
  printf "listener 1883 127.0.0.1\nallow_anonymous false\npassword_file /etc/mosquitto/fixture.passwd\n" >/etc/mosquitto/conf.d/fixture.conf
  systemctl restart mosquitto
  mosquitto_pub -h 127.0.0.1 -u fixture -P fixture-pw -r -t teslamate/cars/2/state -m online
  mosquitto_pub -h 127.0.0.1 -u fixture -P fixture-pw -r -t teslamate/cars/2/battery_level -m 62
  '
fi
if [[ "$source_mode" == tessie ]]; then
  docker exec -t -u preview "$name" expect -f /opt/tic-fixture/tests/installer/install.expect "$source_mode" "$release_url"
else
  docker exec -u preview "$name" bash -euc '
  umask 077
  printf "%s\n" fixture-pw > /home/preview/fixture-credential
  export TIC_SOURCE=mqtt TIC_MQTT_USER=fixture TIC_VEHICLE=2 TIC_CREDENTIAL_FILE=/home/preview/fixture-credential
  installer=$(curl -fsSL "$1") && bash -c "$installer" install-ghost.sh --noninteractive
  rm /home/preview/fixture-credential
  ' _ "$release_url"
fi
docker exec -t -u preview "$name" bash -euc 'installer=$(curl -fsSL "$1") && bash -c "$installer" install-ghost.sh' _ "$release_url"
docker exec "$name" bash -euc '
stat -c "%a %U" /etc/ghost-tesla-ai/ghost.env | grep -qx "640 root"
systemctl is-enabled --quiet ghost-research-lab-archive.timer
systemctl is-active --quiet ghost-optional-intelligence.service
systemctl is-active --quiet ghost-tesla-ai-collector.service
curl -fsS http://127.0.0.1:8766/api/health
test "$(curl -so /dev/null -w "%{http_code}" http://127.0.0.1:8766/api/research-lab)" = 200
test "$(curl -s -o /dev/null -w "%{http_code}" -H "X-Forwarded-For: 192.0.2.1" http://127.0.0.1:8766/api/research-lab)" = 404
systemctl is-active --quiet ghost-preconditioning-shadow.timer
if [[ $(cat /opt/ghost-tesla-ai/VERSION) == 2.0.0-preview.8 ]]; then
  systemctl is-active --quiet ghost-winter-score-sampler.timer
fi
systemctl is-active --quiet ghost-tessie-history.timer
getent passwd tesla-core >/dev/null
' 2>&1
if [[ "$source_mode" == tessie ]]; then
 docker exec "$name" bash -euc '
 stat -c "%a %U" /etc/ghost-tesla-ai/tessie.token | grep -qx "640 root"
 grep -q "^TESSIE_VIN=.*00002$" /etc/ghost-tesla-ai/ghost.env
 '
else
 docker exec "$name" bash -euc '
 stat -c "%a %U" /etc/ghost-tesla-ai/mqtt.password | grep -qx "640 root"
 grep -qx TESLAMATE_CAR_ID=2 /etc/ghost-tesla-ai/ghost.env
 ! grep -q "fixture-pw" /etc/ghost-tesla-ai/ghost.env
 '
fi
if [[ "$source_mode" == mqtt ]]; then
  # Exercise the restricted SSH transport with the CPU worker.
  fingerprint="$(docker exec "$name" ssh-keygen -lf /etc/ssh/ssh_host_ed25519_key.pub | awk '{print $2}')"
  docker exec -t -u preview "$name" expect -f /opt/tic-fixture/tests/installer/pair.expect "$fingerprint"
  docker exec -u tesla-core "$name" bash -euc '
  ! ssh -F /var/lib/ghost-tesla-ai/worker-ssh/config tesla-desktop arbitrary-command </dev/null
  '
  docker exec "$name" systemctl stop ssh.service
  docker exec "$name" systemctl start ghost-research-lab-sync.service
  docker exec "$name" curl -fsS http://127.0.0.1:8766/api/health
fi
# Restart the disposable systemd guest and verify installed services come back.
docker restart -t 10 "$name" >/dev/null
for _ in $(seq 1 40); do
  if docker exec "$name" curl -fsS --max-time 2 http://127.0.0.1:8766/api/health; then break; fi
  sleep 2
done
docker exec "$name" curl -fsS http://127.0.0.1:8766/api/health
docker exec "$name" bash -euc '
sha256sum /etc/ghost-tesla-ai/ghost.env >/tmp/config-before
printf retained >/var/lib/ghost-tesla-ai/models/fixture-sentinel
'
docker exec "$name" bash -euc '
cp /opt/tic-fixture/VERSION /tmp/previous-version
printf "2.0.0-preview.999\n" > /opt/tic-fixture/VERSION
'
docker exec -u preview "$name" bash /opt/tic-fixture/update.sh
docker exec "$name" bash -euc '
grep -qx "2.0.0-preview.999" /opt/ghost-tesla-ai/VERSION
test -n "$(find /var/backups/tesla-intelligence-core -type f -name "*.sqlite3" -print -quit)"
'
docker exec -u preview "$name" bash /opt/tic-fixture/update.sh --rollback
docker exec "$name" bash -euc '
cmp /tmp/previous-version /opt/ghost-tesla-ai/VERSION
sha256sum -c /tmp/config-before
grep -qx retained /var/lib/ghost-tesla-ai/models/fixture-sentinel
curl -fsS http://127.0.0.1:8766/api/health
'
