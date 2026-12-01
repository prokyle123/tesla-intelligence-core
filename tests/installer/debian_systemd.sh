#!/usr/bin/env bash
set -Eeuo pipefail
source_mode="$1"
case "$source_mode" in tessie|mqtt) ;; *) exit 2;; esac
name="tic-installed-$source_mode"
image=tic-debian-installer
cleanup() { docker rm -f "$name" >/dev/null 2>&1 || true; }
trap cleanup EXIT
docker build -t "$image" -f tests/installer/Dockerfile .
docker run -d --name "$name" --privileged --cgroupns=host \
  -v /sys/fs/cgroup:/sys/fs/cgroup:rw --tmpfs /run --tmpfs /run/lock "$image"
docker exec "$name" mkdir -p /tmp/tic-fixture
git archive HEAD | docker exec -i "$name" tar -x -C /tmp/tic-fixture
docker exec "$name" bash -euc '
cd /tmp/tic-fixture
git init -q
git config user.name Fixture
git config user.email fixture@example.invalid
git add -A
git commit -qm fixture
git branch fixture-candidate
chmod -R a+rX /tmp/tic-fixture
chown -R preview:preview /tmp/tic-fixture
systemctl start ssh.service
'
docker exec -d "$name" /usr/bin/python3 -m http.server 18080 --directory /tmp/tic-fixture --bind 127.0.0.1
if [[ "$source_mode" == tessie ]]; then
  docker exec "$name" bash -euc '
  cert=/usr/local/share/ca-certificates/tic-fixture.crt
  openssl req -x509 -newkey rsa:2048 -nodes -keyout /tmp/tessie-fixture.key -out "$cert" -days 1     -subj /CN=api.tessie.com -addext subjectAltName=DNS:api.tessie.com >/dev/null 2>&1
  update-ca-certificates
  printf "127.0.0.1 api.tessie.com\n" >>/etc/hosts'
  docker exec -d "$name" python3 /tmp/tic-fixture/tests/installer/tessie_fixture.py /usr/local/share/ca-certificates/tic-fixture.crt /tmp/tessie-fixture.key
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
docker exec -t -u preview "$name" expect -f /tmp/tic-fixture/tests/installer/install.expect "$source_mode"
docker exec "$name" bash -euc '
stat -c "%a %U" /etc/ghost-tesla-ai/ghost.env | grep -qx "640 root"
systemctl is-enabled --quiet ghost-research-lab-archive.timer
systemctl is-active --quiet ghost-optional-intelligence.service
systemctl is-active --quiet ghost-tesla-ai-collector.service
curl -fsS http://127.0.0.1:8766/api/health
test "$(curl -so /dev/null -w "%{http_code}" http://127.0.0.1:8766/api/research-lab)" = 404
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
  # Exercise actual SSH. The stand-in supplies discovery only, with no CUDA claim.
  printf '#!/bin/sh\necho "Fixture GPU, 6.1"\n' | docker exec -i "$name" tee /usr/local/bin/nvidia-smi >/dev/null
  docker exec "$name" chmod +x /usr/local/bin/nvidia-smi
  fingerprint="$(docker exec "$name" ssh-keygen -lf /etc/ssh/ssh_host_ed25519_key.pub | awk '{print $2}')"
  docker exec -t -u preview "$name" expect -f /tmp/tic-fixture/tests/installer/pair.expect "$fingerprint"
  docker exec -u preview "$name" bash -euc '
  ! ssh -F /var/lib/ghost-tesla-ai/worker-ssh/config tesla-desktop arbitrary-command </dev/null
  '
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
docker exec -u preview "$name" bash /tmp/tic-fixture/update.sh
docker exec -u preview "$name" bash /tmp/tic-fixture/update.sh --rollback
docker exec "$name" bash -euc '
sha256sum -c /tmp/config-before
grep -qx retained /var/lib/ghost-tesla-ai/models/fixture-sentinel
curl -fsS http://127.0.0.1:8766/api/health
'
