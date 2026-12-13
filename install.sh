#!/usr/bin/env bash
set +x
set -Eeuo pipefail

SCRIPT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" 2>/dev/null && pwd || true)"
VERSION=""
if [[ -r "$SCRIPT_DIR/VERSION" ]]; then
  read -r VERSION < "$SCRIPT_DIR/VERSION"
fi
umask 077
REPO_URL="${GHOST_REPO_URL:-https://github.com/prokyle123/tesla-intelligence-core.git}"
INSTALL_DIR="/opt/ghost-tesla-ai"
DATA_DIR="/var/lib/ghost-tesla-ai"
CONF_DIR="/etc/ghost-tesla-ai"

banner(){
  echo "============================================================"
  echo " Tesla Intelligence Core v${VERSION} - Interactive Installer"
  echo "============================================================"
}
fail(){ echo "ERROR: $*" >&2; exit 1; }
yn(){
  local prompt="$1" default="${2:-n}" ans
  if [[ "$default" == "y" ]]; then read -r -p "$prompt [Y/n] " ans || true; ans="${ans:-y}"; else read -r -p "$prompt [y/N] " ans || true; ans="${ans:-n}"; fi
  [[ "$ans" =~ ^[Yy]$ ]]
}
prompt_default(){
  local __var="$1" text="$2" def="$3" val
  read -r -p "$text [$def]: " val || true
  printf -v "$__var" '%s' "${val:-$def}"
}

if [[ "${1:-}" == "--help" ]]; then
  echo "Tesla Intelligence Core: guided installation on 64-bit Debian / Raspberry Pi OS."
  echo "Run as a regular sudo-enabled user. Use update.sh for managed upgrades."
  echo "Usage: bash install.sh [--noninteractive | --stage DIRECTORY | --desktop]"
  exit 0
fi

# curl | bash bootstrap: clone the full repo, then re-run the local installer.
if [[ ! -d "$SCRIPT_DIR/ghost_tesla_ai" ]]; then
  [[ "$EUID" -ne 0 ]] || fail "Run as a regular sudo-enabled user, not sudo bash."
  command -v git >/dev/null 2>&1 || { command -v sudo >/dev/null 2>&1 && sudo apt-get update -y && sudo apt-get install -y git; }
  TMP="$(mktemp -d)"
  trap 'rm -rf "$TMP"' EXIT
  echo "Downloading Tesla Intelligence Core..."
  git clone --depth 1 --branch "${GHOST_REPO_REF:-v2.0.0-preview.8}" "$REPO_URL" "$TMP/repo"
  bash "$TMP/repo/install.sh" "$@"
  exit $?
fi
ROOT="$SCRIPT_DIR"
if [[ "${1:-}" == "--desktop" ]]; then
  shift
  exec bash "$ROOT/scripts/pair_worker.sh" desktop "$@"
fi
if [[ "${1:-}" == "--stage" ]]; then
  [[ $# -eq 2 ]] || fail "Usage: install.sh --stage DIRECTORY"
  exec python3 "$ROOT/scripts/stage_release.py" stage "$2"
fi

NONINTERACTIVE=false
if [[ "${1:-}" == --noninteractive && $# -eq 1 ]]; then
  NONINTERACTIVE=true
  [[ "${TIC_SOURCE:-}" =~ ^(tessie|mqtt)$ ]] || fail "Set TIC_SOURCE to tessie or mqtt."
elif (( $# )); then
  fail "Unknown arguments. Run install.sh --help."
fi

read_secret(){
  local file="$1"
  [[ -f "$file" && -r "$file" ]] || fail "Credential file must be a readable regular file."
  local permissions
  permissions="$(stat -Lc '%a' -- "$file")"
  (( (8#$permissions & 0077) == 0 )) || fail "Credential file must have no group or other permissions."
  cat -- "$file"
}

banner
[[ "$EUID" -ne 0 ]] || fail "Run as a regular sudo-enabled user, not sudo bash."
$NONINTERACTIVE || [[ -t 0 ]] || fail "Interactive terminal required; use the documented terminal command."
command -v sudo >/dev/null 2>&1 || fail "sudo is required"
SUDO=sudo
INSTALL_USER=tesla-core
INSTALL_GROUP=tesla-core
[[ "$(uname -m)" == aarch64 || "$(uname -m)" == x86_64 ]] || fail "A 64-bit ARM or x86 Linux OS is required."
command -v apt-get >/dev/null && command -v systemctl >/dev/null || fail "Debian/Raspberry Pi OS with systemd is required."
( . /etc/os-release
  [[ "${ID:-}" == debian || "${ID:-}" == raspbian || " ${ID_LIKE:-} " == *" debian "* ]]
) || fail "Supported systems use 64-bit Debian or Raspberry Pi OS."
[[ -d /run/systemd/system ]] || fail "systemd must be running."
if $NONINTERACTIVE; then
  sudo -n -v || fail "Noninteractive installation requires sudo without a prompt."
else
  sudo -v
fi
if sudo test -f "$INSTALL_DIR/VERSION" && sudo test -f "$CONF_DIR/ghost.env"; then
  installed="$(sudo cat "$INSTALL_DIR/VERSION")"
  if [[ "$installed" == "$VERSION" ]] && $SUDO systemctl is-active --quiet ghost-tesla-ai-web.service; then
    echo "Version $VERSION is already installed. The web service is active."
    exit 0
  fi
  echo "Existing version $installed found. Use bash update.sh from this source bundle for managed upgrades."
  exit 1
fi
for existing in "$INSTALL_DIR" "$DATA_DIR" "$CONF_DIR" /opt/ghost-intelligence /etc/ghost-intelligence /var/lib/ghost-intelligence /var/lib/ghost-research-lab-pi /etc/systemd/system/ghost-tesla-ai-web.service /usr/local/bin/ghost-ai; do
  if sudo test -e "$existing" || sudo test -L "$existing"; then
    fail "Existing GHOST installation/state detected at $existing. Use update.sh for managed upgrades."
  fi
done
echo "No Tesla control commands. Research candidates stay in shadow mode."
$NONINTERACTIVE || yn "Continue with guided installation?" n || exit 0

ARCH="$(uname -m)"
OS_NAME="$(. /etc/os-release 2>/dev/null; echo "${PRETTY_NAME:-Linux}")"
echo "Platform : $OS_NAME / $ARCH"
echo "Service account: $INSTALL_USER"
echo

# Timezone is important because departure learning uses local wall-clock time.
CURRENT_TZ="$(timedatectl show -p Timezone --value 2>/dev/null || echo UTC)"
if $NONINTERACTIVE; then
  CURRENT_TZ="${TIC_TIMEZONE:-${CURRENT_TZ:-UTC}}"
else
  prompt_default CURRENT_TZ "Timezone for local departure schedules" "${CURRENT_TZ:-UTC}"
fi
[[ "$CURRENT_TZ" != /* && "$CURRENT_TZ" != *..* && -f "/usr/share/zoneinfo/$CURRENT_TZ" ]] || fail "Choose a valid IANA timezone."

ENV_FILE="$CONF_DIR/ghost.env"
cat <<'PROFILES'
  1) Core
  2) Core with local LLM commentary
  3) Core with optional research worker
PROFILES
PROFILE=1
$NONINTERACTIVE || prompt_default PROFILE "Installation profile" "1"
[[ "$PROFILE" =~ ^[123]$ ]] || fail "Choose profile 1, 2 or 3."
echo "Dashboards listen on loopback. Use authenticated SSH forwarding for remote access."
cat <<'TXT'
Telemetry source:
  1) Tessie API (recommended; supports historical backfill)
  2) TeslaMate MQTT
TXT
if $NONINTERACTIVE; then
  SOURCE_CHOICE=1
  [[ "$TIC_SOURCE" != mqtt ]] || SOURCE_CHOICE=2
else
while true; do
  prompt_default SOURCE_CHOICE "Choose source" "1"
  [[ "$SOURCE_CHOICE" == 1 || "$SOURCE_CHOICE" == 2 ]] && break
  echo "Enter 1 or 2."
done
fi
SOURCE_MODE="tessie"
TESSIE_TOKEN=""; TESSIE_VIN=""; MQTT_HOST="127.0.0.1"; MQTT_PORT="1883"; MQTT_USER=""; MQTT_PASSWORD=""; MQTT_TLS="false"; TESLAMATE_CAR_ID="1"
if [[ "$SOURCE_CHOICE" == "2" ]]; then
  SOURCE_MODE="mqtt"
  if $NONINTERACTIVE; then
    MQTT_HOST="${TIC_MQTT_HOST:-127.0.0.1}"
    MQTT_PORT="${TIC_MQTT_PORT:-1883}"
    MQTT_USER="${TIC_MQTT_USER:-}"
    MQTT_TLS="${TIC_MQTT_TLS:-false}"
    [[ "$MQTT_TLS" =~ ^(true|false)$ ]] || fail "TIC_MQTT_TLS must be true or false."
    if [[ -n "${TIC_CREDENTIAL_FILE:-}" ]]; then
      MQTT_PASSWORD="$(read_secret "$TIC_CREDENTIAL_FILE")"
    fi
  else
  prompt_default MQTT_HOST "TeslaMate MQTT host" "127.0.0.1"
  prompt_default MQTT_PORT "TeslaMate MQTT port" "1883"
  read -r -p "MQTT username (blank if none): " MQTT_USER || true
  read -r -s -p "MQTT password (blank if none): " MQTT_PASSWORD || true; echo
  yn "Use MQTT TLS?" n && MQTT_TLS="true"
  fi
else
  if $NONINTERACTIVE; then
    TESSIE_TOKEN="$(read_secret "${TIC_CREDENTIAL_FILE:?Set TIC_CREDENTIAL_FILE to the token file}")"
  else
    read -r -s -p "Tessie API token: " TESSIE_TOKEN || true; echo
  fi
  [[ -n "$TESSIE_TOKEN" ]] || fail "A Tessie token is required for Tessie mode"
fi

EXPECTED_DEPARTURE=""
if $NONINTERACTIVE; then
  EXPECTED_DEPARTURE="${TIC_EXPECTED_DEPARTURE:-}"
else
  read -r -p "Typical departure seed HH:MM (blank = learn with no seed): " EXPECTED_DEPARTURE || true
fi
if [[ -n "$EXPECTED_DEPARTURE" && ! "$EXPECTED_DEPARTURE" =~ ^([01][0-9]|2[0-3]):[0-5][0-9]$ ]]; then fail "Departure must be HH:MM, for example 06:00"; fi
BACKFILL_DAYS=0
if ! $NONINTERACTIVE && [[ "$SOURCE_MODE" == tessie ]]; then
  prompt_default BACKFILL_DAYS "Historical days to learn on first install (0 = none)" "30"
  [[ "$BACKFILL_DAYS" =~ ^[0-9]{1,3}$ ]] || fail "History days must be 0ÃƒÂ¢Ã¢â€šÂ¬Ã¢â‚¬Å“999."
  BACKFILL_DAYS=$((10#$BACKFILL_DAYS))
fi
WEATHER_ENABLED=false
if ! $NONINTERACTIVE && yn "Use Open-Meteo weather based on the vehicle location?" n; then WEATHER_ENABLED=true; fi
DASH_PORT=8766
# Optional evidence services currently use the standard local API port.
if command -v ss >/dev/null && ss -H -ltn "sport = :$DASH_PORT" | grep -q .; then
  fail "Port $DASH_PORT is already in use; no services were changed."
fi
[[ "$MQTT_PORT" =~ ^[0-9]{1,5}$ ]] && ((10#$MQTT_PORT >= 1 && 10#$MQTT_PORT <= 65535)) || fail "Invalid MQTT port."
[[ "$TESLAMATE_CAR_ID" =~ ^[0-9]+$ ]] || fail "Invalid TeslaMate car ID."
# Both systemd and the application read this environment file. Reject ambiguous
# quoting and line breaks rather than corrupting credentials or injecting keys.
for val in "$MQTT_HOST" "$MQTT_USER"; do
  case "$val" in
    *$'\n'*|*$'\r'*|*\"*|*\'*|*\\*|" "*|*" ") fail "Unsupported quote, backslash, or leading/trailing whitespace in source setting." ;;
  esac
done

CONFIG_ECOFLOW=false; ECOFLOW_RIVER3_SN=""
CONFIG_STARLINK=false
if ! $NONINTERACTIVE && yn "Configure advanced optional integrations (EcoFlow, Starlink)?" n; then
if yn "Configure optional EcoFlow RIVER 3 telemetry?" n; then
  CONFIG_ECOFLOW=true
  read -r -p "EcoFlow device serial: " ECOFLOW_RIVER3_SN || true
  [[ "$ECOFLOW_RIVER3_SN" =~ ^[A-Za-z0-9_-]*$ ]] || fail "Invalid EcoFlow serial."
fi
CONFIG_STARLINK=false
if yn "Install optional Starlink local power telemetry support?" n; then CONFIG_STARLINK=true; fi

fi

echo
banner
echo "Checking source authentication and discovering vehicles..."
if [[ "$SOURCE_MODE" == mqtt ]]; then
  if ! /usr/bin/python3 -c 'from paho.mqtt.client import CallbackAPIVersion' 2>/dev/null; then
    $SUDO apt-get update -y
    $SUDO apt-get install -y python3-paho-mqtt
  fi
  choices="$(printf '%s\0' "$MQTT_HOST" "$MQTT_PORT" "$MQTT_USER" "$MQTT_PASSWORD" "$MQTT_TLS" | /usr/bin/python3 "$ROOT/scripts/check_source.py" mqtt)" || fail "TeslaMate authentication or discovery failed. Application files were not installed."
else
  choices="$(printf '%s\0' "$TESSIE_TOKEN" | /usr/bin/python3 "$ROOT/scripts/check_source.py" tessie)" || fail "Tessie authentication or discovery failed. Application files were not installed."
fi
mapfile -t vehicles <<<"$choices"
selected=1
if $NONINTERACTIVE; then
  if [[ -n "${TIC_VEHICLE:-}" ]]; then
    selected=0
    for i in "${!vehicles[@]}"; do
      if [[ "${vehicles[i]}" == "$TIC_VEHICLE" ]]; then selected=$((i+1)); break; fi
    done
    (( selected )) || fail "TIC_VEHICLE did not match a discovered vehicle."
  elif (( ${#vehicles[@]} != 1 )); then
    fail "Multiple vehicles discovered. Set TIC_VEHICLE to a VIN or TeslaMate car ID."
  fi
elif ((${#vehicles[@]} > 1)); then
  for i in "${!vehicles[@]}"; do
    if [[ "$SOURCE_MODE" == tessie ]]; then
      printf '  %d) Vehicle ending in %s\n' "$((i+1))" "${vehicles[i]: -4}"
    else
      printf '  %d) TeslaMate car %s\n' "$((i+1))" "${vehicles[i]}"
    fi
  done
  while true; do
    prompt_default selected "Choose a discovered vehicle" "1"
    [[ "$selected" =~ ^[1-9][0-9]{0,4}$ ]] && (( selected <= ${#vehicles[@]} )) && break
    echo "Choose one of the listed vehicle numbers."
  done
fi
if [[ "$SOURCE_MODE" == tessie ]]; then TESSIE_VIN="${vehicles[selected-1]}"; else TESLAMATE_CAR_ID="${vehicles[selected-1]}"; fi
echo "Source authentication and discovery passed."
echo "Installing operating-system dependencies..."
$SUDO apt-get update -y
$SUDO apt-get install -y git curl ca-certificates python3 python3-venv python3-pip python3-dev build-essential iproute2 openssh-client
# Prefer distro Python packages on Raspberry Pi/Debian; pip is the fallback below.
$SUDO apt-get install -y python3-numpy python3-sklearn python3-flask python3-paho-mqtt python3-joblib python3-waitress 2>/dev/null || true
# Prefer Debian's ARM-friendly PyTorch package when available.
$SUDO apt-get install -y python3-torch 2>/dev/null || true

# Re-check before writing; never overwrite a previous installation.
for existing in "$INSTALL_DIR" "$DATA_DIR" "$CONF_DIR"; do
  if sudo test -e "$existing" || sudo test -L "$existing"; then
    fail "Existing state detected at $existing; refusing to overwrite."
  fi
done
for template in "$ROOT"/systemd/templates/*.in; do
  name="$(basename "${template%.in}")"
  if sudo test -e "/etc/systemd/system/$name" || sudo test -L "/etc/systemd/system/$name"; then
    fail "The unit $name already exists. No application files were changed."
  fi
done
setup_tmp="$(mktemp -d)"
created_units=()
created_user=false
complete=false
cleanup_install(){
  local code=$?
  trap - EXIT
  rm -rf -- "$setup_tmp"
  if ! $complete; then
    if (("${#created_units[@]}")); then
      $SUDO systemctl disable --now "${created_units[@]}" >/dev/null 2>&1 || true
      for name in "${created_units[@]}"; do $SUDO rm -f -- "/etc/systemd/system/$name"; done
      $SUDO systemctl daemon-reload || true
    fi
    $SUDO rm -f -- /usr/local/bin/ghost-ai
    $SUDO rm -rf -- "$INSTALL_DIR" "$DATA_DIR" "$CONF_DIR"
    if $created_user; then $SUDO userdel "$INSTALL_USER" || true; fi
    echo "The incomplete fresh installation was rolled back. Packages installed by apt were retained." >&2
  fi
  exit "$code"
}
trap cleanup_install EXIT
trap 'exit 130' INT
trap 'exit 143' TERM
if ! getent passwd "$INSTALL_USER" >/dev/null; then
  $SUDO useradd --system --user-group --home-dir "$DATA_DIR" --shell /usr/sbin/nologin "$INSTALL_USER"
  created_user=true
fi
$SUDO install -d -m 0755 "$INSTALL_DIR"
$SUDO install -d -m 0700 -o "$INSTALL_USER" -g "$INSTALL_GROUP" "$DATA_DIR" "$DATA_DIR/models" "$DATA_DIR/calibration"
$SUDO install -d -m 0750 -o root -g "$INSTALL_GROUP" "$CONF_DIR"
$SUDO cp -a "$ROOT/ghost_tesla_ai" "$INSTALL_DIR/"
$SUDO cp -a "$ROOT/web" "$INSTALL_DIR/"
$SUDO cp -a "$ROOT/systemd" "$INSTALL_DIR/"
$SUDO cp -a "$ROOT/release-sidecars" "$INSTALL_DIR/"
$SUDO cp -a "$ROOT/optional-intelligence" "$ROOT/research-worker" "$ROOT/scripts" "$ROOT/genesis" "$INSTALL_DIR/"
$SUDO cp "$ROOT/VERSION" "$ROOT/requirements.txt" "$ROOT/requirements-starlink.txt" "$ROOT/update.sh" "$ROOT/uninstall.sh" "$INSTALL_DIR/"

if [[ ! -x "$INSTALL_DIR/venv/bin/python" ]]; then
  $SUDO python3 -m venv --system-site-packages "$INSTALL_DIR/venv"
fi
if ! $SUDO "$INSTALL_DIR/venv/bin/python" - <<'PY'
import flask, numpy, sklearn, joblib, torch, waitress
import paho.mqtt.client
PY
then
  echo "Installing Python runtime packages (PyTorch may take a while)..."
  $SUDO "$INSTALL_DIR/venv/bin/pip" install -r "$INSTALL_DIR/requirements.txt"
fi
if $CONFIG_STARLINK; then
  $SUDO "$INSTALL_DIR/venv/bin/pip" install -r "$INSTALL_DIR/requirements-starlink.txt" || echo "WARN: Starlink optional dependencies failed; core GHOST install will continue."
fi

  TMP_ENV="$setup_tmp/environment"
  cat > "$TMP_ENV" <<ENV
# Tesla Intelligence Core v$VERSION
GHOST_AI_HOST=127.0.0.1
GHOST_AI_PORT=$DASH_PORT
GHOST_AI_DATA_DIR=$DATA_DIR
GHOST_AI_DB=$DATA_DIR/ghost_ai.sqlite3
GHOST_AI_MODEL_DIR=$DATA_DIR/models
SOURCE_MODE=$SOURCE_MODE
TESSIE_BASE_URL=https://api.tessie.com
TESSIE_TOKEN_FILE=$CONF_DIR/tessie.token
TESSIE_VIN=$TESSIE_VIN
TESSIE_POLL_SECONDS=60
TESSIE_USE_CACHE=true
TESSIE_FETCH_BATTERY_WHEN_ACTIVE=true
MQTT_HOST="$MQTT_HOST"
MQTT_PORT=$MQTT_PORT
MQTT_USER="$MQTT_USER"
MQTT_PASSWORD_FILE=$CONF_DIR/mqtt.password
MQTT_TLS=$MQTT_TLS
TESLAMATE_CAR_ID=$TESLAMATE_CAR_ID
SNAPSHOT_SECONDS=60
MIN_TRAIN_ROWS=120
TRAIN_LOOKBACK_DAYS=180
AUTO_PROMOTE=false
PROMOTE_IMPROVEMENT=0.02
EVENT_LOOKBACK_DAYS=60
EVENT_MAX_GAP_MINUTES=20
COLD_SOAK_THRESHOLD_C=10.0
READINESS_TARGET_PACK_F=50.0
READINESS_MIN_ARRIVAL_SOC=20.0
TZ=$CURRENT_TZ
EXPECTED_DEPARTURE=$EXPECTED_DEPARTURE
EXPECTED_DEPARTURE_WINDOW_MINUTES=90
DEPARTURE_LEARNING_ENABLED=true
DEPARTURE_LOOKBACK_DAYS=90
DEPARTURE_PRIOR_STRENGTH=0.55
DEPARTURE_PRIOR_FADE_DAYS=20
NEURAL_CHALLENGER=true
NEURAL_V4_ENABLED=true
NEURAL_GOVERNOR_ENABLED=true
NEURAL_GOVERNOR_AUTO_PROMOTE=false
ECOFLOW_RIVER3_SN=$ECOFLOW_RIVER3_SN
ECOFLOW_APP_CREDENTIALS_FILE=$DATA_DIR/ecoflow_app.json
WEATHER_ENABLED=$WEATHER_ENABLED
WEATHER_CACHE_MINUTES=20
# Shadow-quality report location; model/training data stays separate.
GHOST_QUALITY_DIR=$DATA_DIR/quality
# Optional: override with an existing private GPS-verified trip-sidecar DB.
GHOST_TRIP_OUTCOMES_DB=$DATA_DIR/trip-sequence/prediction-eval-v3.sqlite3
GHOST_TRIP_SHADOW_DIR=$DATA_DIR/trip-sequence
ENV
  $SUDO install -m 640 -o root -g "$INSTALL_GROUP" "$TMP_ENV" "$ENV_FILE"
  rm -f "$TMP_ENV"

if [[ "$SOURCE_MODE" == "tessie" && -n "$TESSIE_TOKEN" ]]; then
  TOKEN_TMP="$setup_tmp/tessie"
  printf '%s\n' "$TESSIE_TOKEN" > "$TOKEN_TMP"
  $SUDO install -m 640 -o root -g "$INSTALL_GROUP" "$TOKEN_TMP" "$CONF_DIR/tessie.token"
  rm -f "$TOKEN_TMP"
fi

if [[ "$SOURCE_MODE" == mqtt && -n "$MQTT_PASSWORD" ]]; then
  MQTT_TMP="$setup_tmp/mqtt"
  printf '%s\n' "$MQTT_PASSWORD" > "$MQTT_TMP"
  $SUDO install -m 0640 -o root -g "$INSTALL_GROUP" "$MQTT_TMP" "$CONF_DIR/mqtt.password"
  rm -f "$MQTT_TMP"
fi
unset TESSIE_TOKEN MQTT_PASSWORD
$SUDO chown -R root:root "$INSTALL_DIR"
$SUDO chmod -R a+rX "$INSTALL_DIR"
$SUDO chown -R "$INSTALL_USER:$INSTALL_GROUP" "$DATA_DIR"
$SUDO chmod 0700 "$DATA_DIR"


# Render generic systemd templates for the selected Linux user.
for t in "$ROOT"/systemd/templates/*.in; do
  [[ -f "$t" ]] || continue
  out="/etc/systemd/system/$(basename "${t%.in}")"
  if sudo test -e "$out" || sudo test -L "$out"; then fail "A service named $(basename "$out") already exists."; fi
  created_units+=("$(basename "$out")")
  sed -e "s/__GHOST_USER__/$INSTALL_USER/g" -e "s/__GHOST_GROUP__/$INSTALL_GROUP/g" "$t" | $SUDO tee "$out" >/dev/null
done

cat <<'WRAP' | $SUDO tee /usr/local/bin/ghost-ai >/dev/null
#!/usr/bin/env bash
cd /opt/ghost-tesla-ai
export PYTHONPATH=/opt/ghost-tesla-ai
exec /opt/ghost-tesla-ai/venv/bin/python -m ghost_tesla_ai.cli "$@"
WRAP
$SUDO chmod 755 /usr/local/bin/ghost-ai

$SUDO -u "$INSTALL_USER" env PYTHONPATH="$INSTALL_DIR" "$INSTALL_DIR/venv/bin/python" -m ghost_tesla_ai.cli init-db >/dev/null
$SUDO systemctl daemon-reload
$SUDO systemctl enable --now ghost-tesla-ai-collector.service ghost-tesla-ai-web.service ghost-tesla-ai-train.timer ghost-tesla-ai-intelligence.timer ghost-tesla-ai-neural.timer ghost-forecast-quality-v2.timer ghost-trip-quality-v32.timer ghost-trip-shadow.timer ghost-research-lab-sync.timer ghost-research-lab-live.timer ghost-research-lab-archive.timer ghost-thermal-range-recorder.timer ghost-thermal-shadow.timer ghost-v5-research.timer ghost-tessie-history.timer ghost-preconditioning-shadow.timer
$SUDO systemctl enable --now ghost-winter-score-sampler.timer
# Quality jobs write read-only assessment reports. A fresh installation may not
# have sufficient telemetry yet; hourly timers will retry automatically.
if [[ -f "$DATA_DIR/ghost_ai.sqlite3" ]]; then
  $SUDO systemctl start ghost-trip-shadow.service || echo "NOTE: Trip shadow learning awaits sufficient event history."
  $SUDO systemctl start ghost-forecast-quality-v2.service || echo "NOTE: Forecast Quality awaits sufficient history."
  $SUDO systemctl start ghost-trip-quality-v32.service || echo "NOTE: Trip Quality awaits sufficient history."
fi
echo "Enabling built-in verified memory, briefings and anomaly investigations (no external AI model required)..."
$SUDO systemctl enable --now ghost-optional-intelligence.service ghost-optional-memory.timer ghost-optional-briefing.timer ghost-optional-patterns.timer
sleep 3

echo
echo "===== VALIDATION ====="
healthy=false
for attempt in {1..30}; do
  if curl --max-time 3 -fsS "http://127.0.0.1:${DASH_PORT}/api/health" >/dev/null; then healthy=true; break; fi
  sleep 2
done
$healthy || fail "Dashboard health check failed; inspect sudo journalctl -u ghost-tesla-ai-web -n 80. Installation is incomplete."
echo "Dashboard/API : PASS"
for unit in ghost-tesla-ai-collector.service ghost-tesla-ai-web.service ghost-optional-intelligence.service ghost-optional-memory.timer ghost-optional-briefing.timer ghost-optional-patterns.timer ghost-research-lab-sync.timer ghost-research-lab-live.timer ghost-research-lab-archive.timer ghost-thermal-range-recorder.timer ghost-thermal-shadow.timer ghost-v5-research.timer ghost-tessie-history.timer ghost-preconditioning-shadow.timer; do
  $SUDO systemctl is-active --quiet "$unit" || fail "$unit is not active; installation is incomplete."
done
$SUDO systemctl --no-pager --plain is-active ghost-tesla-ai-collector.service ghost-tesla-ai-web.service ghost-tesla-ai-intelligence.timer ghost-tesla-ai-neural.timer ghost-forecast-quality-v2.timer ghost-trip-quality-v32.timer ghost-trip-shadow.timer || true
for p in / /research-lab /forecast-quality /trip-quality /vehicle-sensors; do
  status="$(curl -s -o /dev/null -w '%{http_code}' "http://127.0.0.1:${DASH_PORT}$p" || true)"
  [[ "$status" == 200 ]] || fail "Dashboard $p returned HTTP $status."
  echo "Dashboard $p : HTTP $status"
done

complete=true

if $CONFIG_ECOFLOW; then
  echo
  echo "EcoFlow setup (credentials stay on this Pi):"
  $SUDO -u "$INSTALL_USER" env PYTHONPATH="$INSTALL_DIR" "$INSTALL_DIR/venv/bin/python" -m ghost_tesla_ai.ecoflow_setup || echo "WARN: EcoFlow setup was skipped/failed; you can retry later."
  $SUDO systemctl restart ghost-tesla-ai-web.service
fi

if [[ "$SOURCE_MODE" == "tessie" && "$BACKFILL_DAYS" =~ ^[0-9]+$ && "$BACKFILL_DAYS" -gt 0 ]]; then
  echo
  if yn "Start a $BACKFILL_DAYS-day historical backfill now? It can continue while you use the dashboard." y; then
    # Run detached under the service user; log is kept in the GHOST data directory.
    $SUDO -u "$INSTALL_USER" bash -lc "cd '$INSTALL_DIR' && nohup '$INSTALL_DIR/venv/bin/python' -m ghost_tesla_ai.backfill --days '$BACKFILL_DAYS' --interval 300 --train-after > '$DATA_DIR/bootstrap.log' 2>&1 &"
    echo "Historical learning started: $DATA_DIR/bootstrap.log"
  fi
fi

if [[ "$PROFILE" == 2 ]]; then
  bash "$ROOT/scripts/setup_optional.sh" qwen || echo "Model setup did not complete. Evidence briefings are available."
elif [[ "$PROFILE" == 3 ]]; then
  bash "$ROOT/scripts/pair_worker.sh" pi || echo "Pairing did not complete. Core operation is available."
fi

echo
echo "============================================================"
echo " Tesla Intelligence Core: services and dashboard started"
echo " Source authentication and vehicle discovery passed."
echo " Research Lab is available on loopback. Enrolled workers are optional."
echo " Dashboard : http://127.0.0.1:${DASH_PORT}"
echo " Status    : sudo -u $INSTALL_USER ghost-ai status"
echo " Config    : $ENV_FILE"
echo " Data      : $DATA_DIR"
echo "============================================================"
