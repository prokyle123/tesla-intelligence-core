#!/usr/bin/env bash
set -Eeuo pipefail

VERSION="2.0.0-preview.3"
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
  echo "Tesla Intelligence Core $VERSION: guided fresh install on 64-bit Debian / Raspberry Pi OS."
  echo "Run as a regular sudo-enabled user. Existing installations are refused."
  echo "Usage: bash install.sh [--stage DIRECTORY]"
  exit 0
fi

# curl | bash bootstrap: clone the full repo, then re-run the local installer.
SCRIPT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" 2>/dev/null && pwd || true)"
if [[ ! -d "$SCRIPT_DIR/ghost_tesla_ai" ]]; then
  [[ "$EUID" -ne 0 ]] || fail "Run as a regular sudo-enabled user, not sudo bash."
  command -v git >/dev/null 2>&1 || { command -v sudo >/dev/null 2>&1 && sudo apt-get update -y && sudo apt-get install -y git; }
  TMP="$(mktemp -d)"
  trap 'rm -rf "$TMP"' EXIT
  echo "Downloading Tesla Intelligence Core..."
  git clone --depth 1 --branch "${GHOST_REPO_REF:-main}" "$REPO_URL" "$TMP/repo"
  bash "$TMP/repo/install.sh" "$@"
  exit $?
fi
ROOT="$SCRIPT_DIR"
if [[ "${1:-}" == "--stage" ]]; then
  [[ $# -eq 2 ]] || fail "Usage: install.sh --stage DIRECTORY"
  exec python3 "$ROOT/scripts/stage_release.py" stage "$2"
fi

banner
[[ "$EUID" -ne 0 ]] || fail "Run as a regular sudo-enabled user, not sudo bash."
[[ -t 0 ]] || fail "Interactive terminal required; use the documented bash process substitution command."
command -v sudo >/dev/null 2>&1 || fail "sudo is required"
SUDO=sudo
INSTALL_USER="$(id -un)"
INSTALL_GROUP="$(id -gn)"
[[ "$(uname -m)" == aarch64 || "$(uname -m)" == x86_64 ]] || fail "A 64-bit ARM or x86 Linux OS is required."
command -v apt-get >/dev/null && command -v systemctl >/dev/null || fail "Debian/Raspberry Pi OS with systemd is required."
[[ -d /run/systemd/system ]] || fail "systemd must be running."
sudo -v
for existing in "$INSTALL_DIR" "$DATA_DIR" "$CONF_DIR" /opt/ghost-intelligence /etc/ghost-intelligence /var/lib/ghost-intelligence /var/lib/ghost-research-lab-pi /etc/systemd/system/ghost-tesla-ai-web.service /usr/local/bin/ghost-ai; do
  if sudo test -e "$existing" || sudo test -L "$existing"; then
    fail "Existing GHOST installation/state detected at $existing. This preview is fresh-install only; existing data and services were not changed."
  fi
done
echo "PREVIEW: fresh install only; not yet independently tested on bare-metal ARM64."
echo "No Tesla control commands. Research candidates stay in shadow mode."
yn "Continue with guided V2 preview installation?" n || exit 0

ARCH="$(uname -m)"
OS_NAME="$(. /etc/os-release 2>/dev/null; echo "${PRETTY_NAME:-Linux}")"
echo "Platform : $OS_NAME / $ARCH"
echo "User     : $INSTALL_USER"
echo

# Timezone is important because departure learning uses local wall-clock time.
CURRENT_TZ="$(timedatectl show -p Timezone --value 2>/dev/null || echo UTC)"
echo "Using system timezone: $CURRENT_TZ (change separately with timedatectl if incorrect)."

# Check for existing configuration BEFORE asking for an API key.
# Safe upgrades reuse credentials and source settings already on this Pi.
ENV_FILE="$CONF_DIR/ghost.env"
KEEP_CONFIG=false
if [[ -f "$ENV_FILE" ]]; then
  echo "Existing Tesla Intelligence Core configuration found."
  if yn "Reuse existing configuration and credentials?" y; then KEEP_CONFIG=true; fi
fi

if $KEEP_CONFIG; then
  echo "Upgrade mode: keeping existing credentials and skipping first-run setup prompts."
  SOURCE_MODE="$(awk -F= '$1=="SOURCE_MODE" {print $2; exit}' "$ENV_FILE")"
  DASH_PORT="$(awk -F= '$1=="GHOST_AI_PORT" {print $2; exit}' "$ENV_FILE")"
  [[ "$DASH_PORT" =~ ^[0-9]+$ ]] || DASH_PORT=8766
  [[ "$SOURCE_MODE" == "tessie" || "$SOURCE_MODE" == "mqtt" || "$SOURCE_MODE" == "auto" ]] || fail "Invalid saved SOURCE_MODE; choose to reconfigure the installation."
  BACKFILL_DAYS=0
  TESSIE_TOKEN=""
  CONFIG_ECOFLOW=false
  CONFIG_STARLINK=false
  CONFIG_FUNNEL=false
else
cat <<'TXT'
Telemetry source:
  1) Tessie API (recommended; supports historical backfill)
  2) TeslaMate MQTT
TXT
while true; do
  prompt_default SOURCE_CHOICE "Choose source" "1"
  [[ "$SOURCE_CHOICE" == 1 || "$SOURCE_CHOICE" == 2 ]] && break
  echo "Enter 1 or 2."
done
SOURCE_MODE="tessie"
TESSIE_TOKEN=""; TESSIE_VIN=""; MQTT_HOST="127.0.0.1"; MQTT_PORT="1883"; MQTT_USER=""; MQTT_PASSWORD=""; MQTT_TLS="false"; TESLAMATE_CAR_ID="1"
if [[ "$SOURCE_CHOICE" == "2" ]]; then
  SOURCE_MODE="mqtt"
  prompt_default MQTT_HOST "TeslaMate MQTT host" "127.0.0.1"
  prompt_default MQTT_PORT "TeslaMate MQTT port" "1883"
  prompt_default TESLAMATE_CAR_ID "TeslaMate car ID" "1"
  read -r -p "MQTT username (blank if none): " MQTT_USER || true
  read -r -s -p "MQTT password (blank if none): " MQTT_PASSWORD || true; echo
  yn "Use MQTT TLS?" n && MQTT_TLS="true"
else
  read -r -s -p "Tessie API token: " TESSIE_TOKEN || true; echo
  [[ -n "$TESSIE_TOKEN" ]] || fail "A Tessie token is required for Tessie mode"
  read -r -p "Tesla VIN (blank = auto-discover first vehicle): " TESSIE_VIN || true
fi

read -r -p "Typical departure seed HH:MM (blank = learn with no seed): " EXPECTED_DEPARTURE || true
if [[ -n "$EXPECTED_DEPARTURE" && ! "$EXPECTED_DEPARTURE" =~ ^([01][0-9]|2[0-3]):[0-5][0-9]$ ]]; then fail "Departure must be HH:MM, for example 06:00"; fi
BACKFILL_DAYS=0
if [[ "$SOURCE_MODE" == tessie ]]; then
  prompt_default BACKFILL_DAYS "Historical days to learn on first install (0 = none)" "30"
  [[ "$BACKFILL_DAYS" =~ ^[0-9]{1,3}$ ]] || fail "History days must be 0–999."
  BACKFILL_DAYS=$((10#$BACKFILL_DAYS))
fi
DASH_PORT=8766
# Optional evidence services currently use the standard local API port.
if command -v ss >/dev/null && ss -H -ltn "sport = :$DASH_PORT" | grep -q .; then
  fail "Port $DASH_PORT is already in use; no services were changed."
fi
[[ "$MQTT_PORT" =~ ^[0-9]{1,5}$ ]] && ((10#$MQTT_PORT >= 1 && 10#$MQTT_PORT <= 65535)) || fail "Invalid MQTT port."
[[ "$TESLAMATE_CAR_ID" =~ ^[0-9]+$ ]] || fail "Invalid TeslaMate car ID."
# Both systemd and the application read this environment file. Reject ambiguous
# quoting and line breaks rather than corrupting credentials or injecting keys.
for val in "$MQTT_HOST" "$MQTT_USER" "$MQTT_PASSWORD" "$TESSIE_VIN"; do
  case "$val" in
    *$'\n'*|*$'\r'*|*\"*|*\'*|*\\*|" "*|*" ") fail "Unsupported quote, backslash, or leading/trailing whitespace in source setting." ;;
  esac
done

CONFIG_ECOFLOW=false; ECOFLOW_RIVER3_SN=""
CONFIG_STARLINK=false; CONFIG_FUNNEL=false
if yn "Configure advanced optional integrations (EcoFlow, Starlink, Tailscale Funnel)?" n; then
if yn "Configure optional EcoFlow RIVER 3 telemetry?" n; then
  CONFIG_ECOFLOW=true
  read -r -p "EcoFlow device serial: " ECOFLOW_RIVER3_SN || true
  [[ "$ECOFLOW_RIVER3_SN" =~ ^[A-Za-z0-9_-]*$ ]] || fail "Invalid EcoFlow serial."
fi
CONFIG_STARLINK=false
if yn "Install optional Starlink local power telemetry support?" n; then CONFIG_STARLINK=true; fi
CONFIG_FUNNEL=false
if yn "Configure optional PIN-protected Tailscale Funnel after install?" n; then CONFIG_FUNNEL=true; fi
fi
fi

echo
banner
echo "Installing operating-system dependencies..."
$SUDO apt-get update -y
$SUDO apt-get install -y git curl ca-certificates python3 python3-venv python3-pip python3-dev build-essential
# Prefer distro Python packages on Raspberry Pi/Debian; pip is the fallback below.
$SUDO apt-get install -y python3-numpy python3-sklearn python3-flask python3-paho-mqtt python3-joblib 2>/dev/null || true
# Prefer Debian's ARM-friendly PyTorch package when available.
$SUDO apt-get install -y python3-torch 2>/dev/null || true

# Refuse a downgrade that would silently delete manually deployed add-ons.
# These files are present on upgraded Ghost installations, but may be absent
# from older public branches. A major release must ship them before it can
# replace that existing installation.
for extra in \
  ghost_tesla_ai/forecast_quality_v2_api.py \
  ghost_tesla_ai/trip_quality_v3_api.py \
  ghost_tesla_ai/vehicle_sensors_v1.py \
  web/templates/forecast_quality_v2.html \
  web/templates/trip_quality_v3.html \
  web/templates/trip_quality_v31.html \
  web/templates/ghost_vehicle_sensors.html; do
  if [[ -f "$INSTALL_DIR/$extra" && ! -f "$ROOT/$extra" ]]; then
    fail "Release is missing installed feature $extra; refusing to overwrite your working dashboard. Update the release source first."
  fi
done

# Back up code only. Runtime history/models live separately and are never deleted here.
if [[ -d "$INSTALL_DIR" ]]; then
  BACKUP="${INSTALL_DIR}.backup-$(date +%Y%m%d-%H%M%S)"
  $SUDO cp -a "$INSTALL_DIR" "$BACKUP"
  echo "Code backup: $BACKUP"
fi
$SUDO mkdir -p "$INSTALL_DIR" "$DATA_DIR/models" "$DATA_DIR/calibration"
$SUDO install -d -m 0750 -o root -g "$INSTALL_GROUP" "$CONF_DIR"
$SUDO rm -rf "$INSTALL_DIR/ghost_tesla_ai" "$INSTALL_DIR/web" "$INSTALL_DIR/systemd" "$INSTALL_DIR/release-sidecars"
$SUDO cp -a "$ROOT/ghost_tesla_ai" "$INSTALL_DIR/"
$SUDO cp -a "$ROOT/web" "$INSTALL_DIR/"
$SUDO cp -a "$ROOT/systemd" "$INSTALL_DIR/"
$SUDO cp -a "$ROOT/release-sidecars" "$INSTALL_DIR/"
$SUDO cp -a "$ROOT/optional-intelligence" "$ROOT/research-worker" "$ROOT/scripts" "$INSTALL_DIR/"
$SUDO cp "$ROOT/VERSION" "$ROOT/requirements.txt" "$ROOT/requirements-starlink.txt" "$INSTALL_DIR/"

if [[ ! -x "$INSTALL_DIR/venv/bin/python" ]]; then
  $SUDO python3 -m venv --system-site-packages "$INSTALL_DIR/venv"
fi
$SUDO "$INSTALL_DIR/venv/bin/python" -m pip install --upgrade pip wheel >/dev/null
if ! $SUDO "$INSTALL_DIR/venv/bin/python" - <<'PY'
import flask, numpy, sklearn, joblib, torch
import paho.mqtt.client
PY
then
  echo "Installing Python runtime packages (PyTorch may take a while)..."
  $SUDO "$INSTALL_DIR/venv/bin/pip" install -r "$INSTALL_DIR/requirements.txt"
fi
if $CONFIG_STARLINK; then
  $SUDO "$INSTALL_DIR/venv/bin/pip" install -r "$INSTALL_DIR/requirements-starlink.txt" || echo "WARN: Starlink optional dependencies failed; core GHOST install will continue."
fi

# KEEP_CONFIG was resolved before credential prompts. Never overwrite saved
# credentials just because the app was upgraded.
if $KEEP_CONFIG; then echo "Preserving existing configuration: $ENV_FILE"; fi

if ! $KEEP_CONFIG; then
  TMP_ENV="$(mktemp)"
  cat > "$TMP_ENV" <<ENV
# Tesla Intelligence Core v$VERSION
GHOST_AI_HOST=0.0.0.0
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
MQTT_PASSWORD="$MQTT_PASSWORD"
MQTT_TLS=$MQTT_TLS
TESLAMATE_CAR_ID=$TESLAMATE_CAR_ID
SNAPSHOT_SECONDS=60
MIN_TRAIN_ROWS=120
TRAIN_LOOKBACK_DAYS=180
AUTO_PROMOTE=true
PROMOTE_IMPROVEMENT=0.02
EVENT_LOOKBACK_DAYS=60
EVENT_MAX_GAP_MINUTES=20
COLD_SOAK_THRESHOLD_C=10.0
READINESS_TARGET_PACK_F=50.0
READINESS_MIN_ARRIVAL_SOC=20.0
EXPECTED_DEPARTURE=$EXPECTED_DEPARTURE
EXPECTED_DEPARTURE_WINDOW_MINUTES=90
DEPARTURE_LEARNING_ENABLED=true
DEPARTURE_LOOKBACK_DAYS=90
DEPARTURE_PRIOR_STRENGTH=0.55
DEPARTURE_PRIOR_FADE_DAYS=20
NEURAL_CHALLENGER=true
NEURAL_V4_ENABLED=true
NEURAL_GOVERNOR_ENABLED=true
NEURAL_GOVERNOR_AUTO_PROMOTE=true
ECOFLOW_RIVER3_SN=$ECOFLOW_RIVER3_SN
ECOFLOW_APP_CREDENTIALS_FILE=$DATA_DIR/ecoflow_app.json
WEATHER_ENABLED=true
WEATHER_CACHE_MINUTES=20
# Shadow-quality report location; model/training data stays separate.
GHOST_QUALITY_DIR=$DATA_DIR/quality
# Optional: override with an existing private GPS-verified trip-sidecar DB.
GHOST_TRIP_OUTCOMES_DB=$DATA_DIR/trip-sequence/prediction-eval-v3.sqlite3
GHOST_TRIP_SHADOW_DIR=$DATA_DIR/trip-sequence
ENV
  $SUDO install -m 640 -o root -g "$INSTALL_GROUP" "$TMP_ENV" "$ENV_FILE"
  rm -f "$TMP_ENV"
fi

if [[ "$SOURCE_MODE" == "tessie" && -n "$TESSIE_TOKEN" ]]; then
  TOKEN_TMP="$(mktemp)"
  printf '%s\n' "$TESSIE_TOKEN" > "$TOKEN_TMP"
  $SUDO install -m 640 -o root -g "$INSTALL_GROUP" "$TOKEN_TMP" "$CONF_DIR/tessie.token"
  rm -f "$TOKEN_TMP"
fi

$SUDO chown -R "$INSTALL_USER:$INSTALL_GROUP" "$INSTALL_DIR" "$DATA_DIR"

# Render generic systemd templates for the selected Linux user.
for t in "$ROOT"/systemd/templates/*.in; do
  [[ -f "$t" ]] || continue
  out="/etc/systemd/system/$(basename "${t%.in}")"
  sed "s/__GHOST_USER__/$INSTALL_USER/g" "$t" | $SUDO tee "$out" >/dev/null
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
$SUDO systemctl enable --now ghost-tesla-ai-collector.service ghost-tesla-ai-web.service ghost-tesla-ai-train.timer ghost-tesla-ai-intelligence.timer ghost-tesla-ai-neural.timer ghost-forecast-quality-v2.timer ghost-trip-quality-v32.timer ghost-trip-shadow.timer ghost-research-lab-sync.timer ghost-research-lab-archive.timer ghost-thermal-range-recorder.timer ghost-v5-research.timer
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

if $CONFIG_FUNNEL; then
  echo
  if ! command -v tailscale >/dev/null 2>&1; then
    echo "Tailscale is not installed. Core Tesla Intelligence Core is complete; install/connect Tailscale, then run:"
    echo "  sudo -u $INSTALL_USER $INSTALL_DIR/venv/bin/python -m ghost_tesla_ai.funnel_pin_setup"
    echo "  sudo systemctl enable --now ghost-tesla-ai-funnel-gateway.service"
    echo "  sudo tailscale funnel --bg http://127.0.0.1:8777"
  elif ! tailscale status >/dev/null 2>&1; then
    echo "Tailscale is installed but not connected. Run 'sudo tailscale up', then use the commands shown in docs/REMOTE_ACCESS.md."
  else
    $SUDO -u "$INSTALL_USER" env PYTHONPATH="$INSTALL_DIR" "$INSTALL_DIR/venv/bin/python" -m ghost_tesla_ai.funnel_pin_setup
    $SUDO systemctl enable --now ghost-tesla-ai-funnel-gateway.service
    $SUDO tailscale funnel --bg http://127.0.0.1:8777 || echo "WARN: Funnel could not be enabled automatically. See docs/REMOTE_ACCESS.md."
  fi
fi

IP="$(hostname -I 2>/dev/null | awk '{print $1}')"
echo
echo "===== VALIDATION ====="
healthy=false
for attempt in {1..30}; do
  if curl --max-time 3 -fsS "http://127.0.0.1:${DASH_PORT}/api/health" >/dev/null; then healthy=true; break; fi
  sleep 2
done
$healthy || fail "Dashboard health check failed; inspect sudo journalctl -u ghost-tesla-ai-web -n 80. Installation is incomplete."
echo "Dashboard/API : PASS"
for unit in ghost-tesla-ai-collector.service ghost-tesla-ai-web.service ghost-optional-intelligence.service ghost-optional-memory.timer ghost-optional-briefing.timer ghost-optional-patterns.timer ghost-research-lab-sync.timer ghost-research-lab-archive.timer ghost-thermal-range-recorder.timer ghost-v5-research.timer; do
  $SUDO systemctl is-active --quiet "$unit" || fail "$unit is not active; installation is incomplete."
done
$SUDO systemctl --no-pager --plain is-active ghost-tesla-ai-collector.service ghost-tesla-ai-web.service ghost-tesla-ai-intelligence.timer ghost-tesla-ai-neural.timer ghost-forecast-quality-v2.timer ghost-trip-quality-v32.timer ghost-trip-shadow.timer || true
for p in /forecast-quality /trip-quality /vehicle-sensors; do
  status="$(curl -s -o /dev/null -w '%{http_code}' "http://127.0.0.1:${DASH_PORT}$p" || true)"
  echo "Dashboard $p : HTTP $status"
done

echo
echo "============================================================"
echo " Tesla Intelligence Core preview: services and dashboard started"
echo " Telemetry authentication/data still needs verification in the dashboard."
echo " Research Lab UI requires enrolled Tailscale access; GPU worker is optional."
echo " Dashboard : http://${IP:-localhost}:${DASH_PORT}"
echo " Status    : ghost-ai status"
echo " Config    : $ENV_FILE"
echo " Data      : $DATA_DIR"
echo "============================================================"
\n'* && "$val" != *

CONFIG_ECOFLOW=false; ECOFLOW_RIVER3_SN=""
if yn "Configure optional EcoFlow RIVER 3 telemetry?" n; then
  CONFIG_ECOFLOW=true
  read -r -p "EcoFlow device serial: " ECOFLOW_RIVER3_SN || true
fi
CONFIG_STARLINK=false
if yn "Install optional Starlink local power telemetry support?" n; then CONFIG_STARLINK=true; fi
CONFIG_FUNNEL=false
if yn "Configure optional PIN-protected Tailscale Funnel after install?" n; then CONFIG_FUNNEL=true; fi
fi

echo
banner
echo "Installing operating-system dependencies..."
$SUDO apt-get update -y
$SUDO apt-get install -y git curl ca-certificates python3 python3-venv python3-pip python3-dev build-essential
# Prefer distro Python packages on Raspberry Pi/Debian; pip is the fallback below.
$SUDO apt-get install -y python3-numpy python3-sklearn python3-flask python3-paho-mqtt python3-joblib 2>/dev/null || true
# Prefer Debian's ARM-friendly PyTorch package when available.
$SUDO apt-get install -y python3-torch 2>/dev/null || true

# Refuse a downgrade that would silently delete manually deployed add-ons.
# These files are present on upgraded Ghost installations, but may be absent
# from older public branches. A major release must ship them before it can
# replace that existing installation.
for extra in \
  ghost_tesla_ai/forecast_quality_v2_api.py \
  ghost_tesla_ai/trip_quality_v3_api.py \
  ghost_tesla_ai/vehicle_sensors_v1.py \
  web/templates/forecast_quality_v2.html \
  web/templates/trip_quality_v3.html \
  web/templates/trip_quality_v31.html \
  web/templates/ghost_vehicle_sensors.html; do
  if [[ -f "$INSTALL_DIR/$extra" && ! -f "$ROOT/$extra" ]]; then
    fail "Release is missing installed feature $extra; refusing to overwrite your working dashboard. Update the release source first."
  fi
done

# Back up code only. Runtime history/models live separately and are never deleted here.
if [[ -d "$INSTALL_DIR" ]]; then
  BACKUP="${INSTALL_DIR}.backup-$(date +%Y%m%d-%H%M%S)"
  $SUDO cp -a "$INSTALL_DIR" "$BACKUP"
  echo "Code backup: $BACKUP"
fi
$SUDO mkdir -p "$INSTALL_DIR" "$DATA_DIR/models" "$DATA_DIR/calibration" "$CONF_DIR"
$SUDO rm -rf "$INSTALL_DIR/ghost_tesla_ai" "$INSTALL_DIR/web" "$INSTALL_DIR/systemd" "$INSTALL_DIR/release-sidecars"
$SUDO cp -a "$ROOT/ghost_tesla_ai" "$INSTALL_DIR/"
$SUDO cp -a "$ROOT/web" "$INSTALL_DIR/"
$SUDO cp -a "$ROOT/systemd" "$INSTALL_DIR/"
$SUDO cp -a "$ROOT/release-sidecars" "$INSTALL_DIR/"
$SUDO cp -a "$ROOT/optional-intelligence" "$ROOT/research-worker" "$ROOT/scripts" "$INSTALL_DIR/"
$SUDO cp "$ROOT/VERSION" "$ROOT/requirements.txt" "$ROOT/requirements-starlink.txt" "$INSTALL_DIR/"

if [[ ! -x "$INSTALL_DIR/venv/bin/python" ]]; then
  $SUDO python3 -m venv --system-site-packages "$INSTALL_DIR/venv"
fi
$SUDO "$INSTALL_DIR/venv/bin/python" -m pip install --upgrade pip wheel >/dev/null
if ! $SUDO "$INSTALL_DIR/venv/bin/python" - <<'PY'
import flask, numpy, sklearn, joblib, torch
import paho.mqtt.client
PY
then
  echo "Installing Python runtime packages (PyTorch may take a while)..."
  $SUDO "$INSTALL_DIR/venv/bin/pip" install -r "$INSTALL_DIR/requirements.txt"
fi
if $CONFIG_STARLINK; then
  $SUDO "$INSTALL_DIR/venv/bin/pip" install -r "$INSTALL_DIR/requirements-starlink.txt" || echo "WARN: Starlink optional dependencies failed; core GHOST install will continue."
fi

# KEEP_CONFIG was resolved before credential prompts. Never overwrite saved
# credentials just because the app was upgraded.
if $KEEP_CONFIG; then echo "Preserving existing configuration: $ENV_FILE"; fi

if ! $KEEP_CONFIG; then
  TMP_ENV="$(mktemp)"
  cat > "$TMP_ENV" <<ENV
# Tesla Intelligence Core v$VERSION
GHOST_AI_HOST=0.0.0.0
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
MQTT_HOST=$MQTT_HOST
MQTT_PORT=$MQTT_PORT
MQTT_USER=$MQTT_USER
MQTT_PASSWORD=$MQTT_PASSWORD
MQTT_TLS=$MQTT_TLS
TESLAMATE_CAR_ID=$TESLAMATE_CAR_ID
SNAPSHOT_SECONDS=60
MIN_TRAIN_ROWS=120
TRAIN_LOOKBACK_DAYS=180
AUTO_PROMOTE=true
PROMOTE_IMPROVEMENT=0.02
EVENT_LOOKBACK_DAYS=60
EVENT_MAX_GAP_MINUTES=20
COLD_SOAK_THRESHOLD_C=10.0
READINESS_TARGET_PACK_F=50.0
READINESS_MIN_ARRIVAL_SOC=20.0
EXPECTED_DEPARTURE=$EXPECTED_DEPARTURE
EXPECTED_DEPARTURE_WINDOW_MINUTES=90
DEPARTURE_LEARNING_ENABLED=true
DEPARTURE_LOOKBACK_DAYS=90
DEPARTURE_PRIOR_STRENGTH=0.55
DEPARTURE_PRIOR_FADE_DAYS=20
NEURAL_CHALLENGER=true
NEURAL_V4_ENABLED=true
NEURAL_GOVERNOR_ENABLED=true
NEURAL_GOVERNOR_AUTO_PROMOTE=true
ECOFLOW_RIVER3_SN=$ECOFLOW_RIVER3_SN
ECOFLOW_APP_CREDENTIALS_FILE=$DATA_DIR/ecoflow_app.json
WEATHER_ENABLED=true
WEATHER_CACHE_MINUTES=20
# Shadow-quality report location; model/training data stays separate.
GHOST_QUALITY_DIR=$DATA_DIR/quality
# Optional: override with an existing private GPS-verified trip-sidecar DB.
GHOST_TRIP_OUTCOMES_DB=$DATA_DIR/trip-sequence/prediction-eval-v3.sqlite3
GHOST_TRIP_SHADOW_DIR=$DATA_DIR/trip-sequence
ENV
  $SUDO install -m 640 -o root -g "$INSTALL_GROUP" "$TMP_ENV" "$ENV_FILE"
  rm -f "$TMP_ENV"
fi

if [[ "$SOURCE_MODE" == "tessie" && -n "$TESSIE_TOKEN" ]]; then
  printf '%s\n' "$TESSIE_TOKEN" | $SUDO tee "$CONF_DIR/tessie.token" >/dev/null
  $SUDO chmod 640 "$CONF_DIR/tessie.token"
  $SUDO chown root:"$INSTALL_GROUP" "$CONF_DIR/tessie.token"
fi

$SUDO chown -R "$INSTALL_USER:$INSTALL_GROUP" "$INSTALL_DIR" "$DATA_DIR"

# Render generic systemd templates for the selected Linux user.
for t in "$ROOT"/systemd/templates/*.in; do
  [[ -f "$t" ]] || continue
  out="/etc/systemd/system/$(basename "${t%.in}")"
  sed "s/__GHOST_USER__/$INSTALL_USER/g" "$t" | $SUDO tee "$out" >/dev/null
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
$SUDO systemctl enable --now ghost-tesla-ai-collector.service ghost-tesla-ai-web.service ghost-tesla-ai-train.timer ghost-tesla-ai-intelligence.timer ghost-tesla-ai-neural.timer ghost-forecast-quality-v2.timer ghost-trip-quality-v32.timer ghost-trip-shadow.timer ghost-research-lab-sync.timer ghost-research-lab-archive.timer ghost-thermal-range-recorder.timer ghost-v5-research.timer
# Quality jobs write read-only assessment reports. A fresh installation may not
# have sufficient telemetry yet; hourly timers will retry automatically.
if [[ -f "$DATA_DIR/ghost_ai.sqlite3" ]]; then
  $SUDO systemctl start ghost-trip-shadow.service || echo "NOTE: Trip shadow learning awaits sufficient event history."
  $SUDO systemctl start ghost-forecast-quality-v2.service || echo "NOTE: Forecast Quality awaits sufficient history."
  $SUDO systemctl start ghost-trip-quality-v32.service || echo "NOTE: Trip Quality awaits sufficient history."
fi
sleep 3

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

if $CONFIG_FUNNEL; then
  echo
  if ! command -v tailscale >/dev/null 2>&1; then
    echo "Tailscale is not installed. Core Tesla Intelligence Core is complete; install/connect Tailscale, then run:"
    echo "  sudo -u $INSTALL_USER $INSTALL_DIR/venv/bin/python -m ghost_tesla_ai.funnel_pin_setup"
    echo "  sudo systemctl enable --now ghost-tesla-ai-funnel-gateway.service"
    echo "  sudo tailscale funnel --bg http://127.0.0.1:8777"
  elif ! tailscale status >/dev/null 2>&1; then
    echo "Tailscale is installed but not connected. Run 'sudo tailscale up', then use the commands shown in docs/REMOTE_ACCESS.md."
  else
    $SUDO -u "$INSTALL_USER" env PYTHONPATH="$INSTALL_DIR" "$INSTALL_DIR/venv/bin/python" -m ghost_tesla_ai.funnel_pin_setup
    $SUDO systemctl enable --now ghost-tesla-ai-funnel-gateway.service
    $SUDO tailscale funnel --bg http://127.0.0.1:8777 || echo "WARN: Funnel could not be enabled automatically. See docs/REMOTE_ACCESS.md."
  fi
fi

IP="$(hostname -I 2>/dev/null | awk '{print $1}')"
echo
echo "===== VALIDATION ====="
if curl -fsS "http://127.0.0.1:${DASH_PORT}/api/health" >/dev/null; then echo "Dashboard/API : PASS"; else echo "Dashboard/API : STARTING (check: sudo journalctl -u ghost-tesla-ai-web -n 80)"; fi
$SUDO systemctl --no-pager --plain is-active ghost-tesla-ai-collector.service ghost-tesla-ai-web.service ghost-tesla-ai-intelligence.timer ghost-tesla-ai-neural.timer ghost-forecast-quality-v2.timer ghost-trip-quality-v32.timer ghost-trip-shadow.timer || true
for p in /forecast-quality /trip-quality /vehicle-sensors; do
  status="$(curl -s -o /dev/null -w '%{http_code}' "http://127.0.0.1:${DASH_PORT}$p" || true)"
  echo "Dashboard $p : HTTP $status"
done

echo
echo "============================================================"
echo " Tesla Intelligence Core installed"
echo " Dashboard : http://${IP:-localhost}:${DASH_PORT}"
echo " Status    : ghost-ai status"
echo " Config    : $ENV_FILE"
echo " Data      : $DATA_DIR"
echo "============================================================"
\r'* && "$val" != *\"* && "$val" != *\'* && "$val" != *\\* && "$val" != " "* && "$val" != *" " ]] || fail "Unsupported quote, backslash, or leading/trailing whitespace in source setting."
done

CONFIG_ECOFLOW=false; ECOFLOW_RIVER3_SN=""
if yn "Configure optional EcoFlow RIVER 3 telemetry?" n; then
  CONFIG_ECOFLOW=true
  read -r -p "EcoFlow device serial: " ECOFLOW_RIVER3_SN || true
fi
CONFIG_STARLINK=false
if yn "Install optional Starlink local power telemetry support?" n; then CONFIG_STARLINK=true; fi
CONFIG_FUNNEL=false
if yn "Configure optional PIN-protected Tailscale Funnel after install?" n; then CONFIG_FUNNEL=true; fi
fi

echo
banner
echo "Installing operating-system dependencies..."
$SUDO apt-get update -y
$SUDO apt-get install -y git curl ca-certificates python3 python3-venv python3-pip python3-dev build-essential
# Prefer distro Python packages on Raspberry Pi/Debian; pip is the fallback below.
$SUDO apt-get install -y python3-numpy python3-sklearn python3-flask python3-paho-mqtt python3-joblib 2>/dev/null || true
# Prefer Debian's ARM-friendly PyTorch package when available.
$SUDO apt-get install -y python3-torch 2>/dev/null || true

# Refuse a downgrade that would silently delete manually deployed add-ons.
# These files are present on upgraded Ghost installations, but may be absent
# from older public branches. A major release must ship them before it can
# replace that existing installation.
for extra in \
  ghost_tesla_ai/forecast_quality_v2_api.py \
  ghost_tesla_ai/trip_quality_v3_api.py \
  ghost_tesla_ai/vehicle_sensors_v1.py \
  web/templates/forecast_quality_v2.html \
  web/templates/trip_quality_v3.html \
  web/templates/trip_quality_v31.html \
  web/templates/ghost_vehicle_sensors.html; do
  if [[ -f "$INSTALL_DIR/$extra" && ! -f "$ROOT/$extra" ]]; then
    fail "Release is missing installed feature $extra; refusing to overwrite your working dashboard. Update the release source first."
  fi
done

# Back up code only. Runtime history/models live separately and are never deleted here.
if [[ -d "$INSTALL_DIR" ]]; then
  BACKUP="${INSTALL_DIR}.backup-$(date +%Y%m%d-%H%M%S)"
  $SUDO cp -a "$INSTALL_DIR" "$BACKUP"
  echo "Code backup: $BACKUP"
fi
$SUDO mkdir -p "$INSTALL_DIR" "$DATA_DIR/models" "$DATA_DIR/calibration" "$CONF_DIR"
$SUDO rm -rf "$INSTALL_DIR/ghost_tesla_ai" "$INSTALL_DIR/web" "$INSTALL_DIR/systemd" "$INSTALL_DIR/release-sidecars"
$SUDO cp -a "$ROOT/ghost_tesla_ai" "$INSTALL_DIR/"
$SUDO cp -a "$ROOT/web" "$INSTALL_DIR/"
$SUDO cp -a "$ROOT/systemd" "$INSTALL_DIR/"
$SUDO cp -a "$ROOT/release-sidecars" "$INSTALL_DIR/"
$SUDO cp -a "$ROOT/optional-intelligence" "$ROOT/research-worker" "$ROOT/scripts" "$INSTALL_DIR/"
$SUDO cp "$ROOT/VERSION" "$ROOT/requirements.txt" "$ROOT/requirements-starlink.txt" "$INSTALL_DIR/"

if [[ ! -x "$INSTALL_DIR/venv/bin/python" ]]; then
  $SUDO python3 -m venv --system-site-packages "$INSTALL_DIR/venv"
fi
$SUDO "$INSTALL_DIR/venv/bin/python" -m pip install --upgrade pip wheel >/dev/null
if ! $SUDO "$INSTALL_DIR/venv/bin/python" - <<'PY'
import flask, numpy, sklearn, joblib, torch
import paho.mqtt.client
PY
then
  echo "Installing Python runtime packages (PyTorch may take a while)..."
  $SUDO "$INSTALL_DIR/venv/bin/pip" install -r "$INSTALL_DIR/requirements.txt"
fi
if $CONFIG_STARLINK; then
  $SUDO "$INSTALL_DIR/venv/bin/pip" install -r "$INSTALL_DIR/requirements-starlink.txt" || echo "WARN: Starlink optional dependencies failed; core GHOST install will continue."
fi

# KEEP_CONFIG was resolved before credential prompts. Never overwrite saved
# credentials just because the app was upgraded.
if $KEEP_CONFIG; then echo "Preserving existing configuration: $ENV_FILE"; fi

if ! $KEEP_CONFIG; then
  TMP_ENV="$(mktemp)"
  cat > "$TMP_ENV" <<ENV
# Tesla Intelligence Core v$VERSION
GHOST_AI_HOST=0.0.0.0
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
MQTT_HOST=$MQTT_HOST
MQTT_PORT=$MQTT_PORT
MQTT_USER=$MQTT_USER
MQTT_PASSWORD=$MQTT_PASSWORD
MQTT_TLS=$MQTT_TLS
TESLAMATE_CAR_ID=$TESLAMATE_CAR_ID
SNAPSHOT_SECONDS=60
MIN_TRAIN_ROWS=120
TRAIN_LOOKBACK_DAYS=180
AUTO_PROMOTE=true
PROMOTE_IMPROVEMENT=0.02
EVENT_LOOKBACK_DAYS=60
EVENT_MAX_GAP_MINUTES=20
COLD_SOAK_THRESHOLD_C=10.0
READINESS_TARGET_PACK_F=50.0
READINESS_MIN_ARRIVAL_SOC=20.0
EXPECTED_DEPARTURE=$EXPECTED_DEPARTURE
EXPECTED_DEPARTURE_WINDOW_MINUTES=90
DEPARTURE_LEARNING_ENABLED=true
DEPARTURE_LOOKBACK_DAYS=90
DEPARTURE_PRIOR_STRENGTH=0.55
DEPARTURE_PRIOR_FADE_DAYS=20
NEURAL_CHALLENGER=true
NEURAL_V4_ENABLED=true
NEURAL_GOVERNOR_ENABLED=true
NEURAL_GOVERNOR_AUTO_PROMOTE=true
ECOFLOW_RIVER3_SN=$ECOFLOW_RIVER3_SN
ECOFLOW_APP_CREDENTIALS_FILE=$DATA_DIR/ecoflow_app.json
WEATHER_ENABLED=true
WEATHER_CACHE_MINUTES=20
# Shadow-quality report location; model/training data stays separate.
GHOST_QUALITY_DIR=$DATA_DIR/quality
# Optional: override with an existing private GPS-verified trip-sidecar DB.
GHOST_TRIP_OUTCOMES_DB=$DATA_DIR/trip-sequence/prediction-eval-v3.sqlite3
GHOST_TRIP_SHADOW_DIR=$DATA_DIR/trip-sequence
ENV
  $SUDO install -m 640 -o root -g "$INSTALL_GROUP" "$TMP_ENV" "$ENV_FILE"
  rm -f "$TMP_ENV"
fi

if [[ "$SOURCE_MODE" == "tessie" && -n "$TESSIE_TOKEN" ]]; then
  printf '%s\n' "$TESSIE_TOKEN" | $SUDO tee "$CONF_DIR/tessie.token" >/dev/null
  $SUDO chmod 640 "$CONF_DIR/tessie.token"
  $SUDO chown root:"$INSTALL_GROUP" "$CONF_DIR/tessie.token"
fi

$SUDO chown -R "$INSTALL_USER:$INSTALL_GROUP" "$INSTALL_DIR" "$DATA_DIR"

# Render generic systemd templates for the selected Linux user.
for t in "$ROOT"/systemd/templates/*.in; do
  [[ -f "$t" ]] || continue
  out="/etc/systemd/system/$(basename "${t%.in}")"
  sed "s/__GHOST_USER__/$INSTALL_USER/g" "$t" | $SUDO tee "$out" >/dev/null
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
$SUDO systemctl enable --now ghost-tesla-ai-collector.service ghost-tesla-ai-web.service ghost-tesla-ai-train.timer ghost-tesla-ai-intelligence.timer ghost-tesla-ai-neural.timer ghost-forecast-quality-v2.timer ghost-trip-quality-v32.timer ghost-trip-shadow.timer ghost-research-lab-sync.timer ghost-research-lab-archive.timer ghost-thermal-range-recorder.timer ghost-v5-research.timer
# Quality jobs write read-only assessment reports. A fresh installation may not
# have sufficient telemetry yet; hourly timers will retry automatically.
if [[ -f "$DATA_DIR/ghost_ai.sqlite3" ]]; then
  $SUDO systemctl start ghost-trip-shadow.service || echo "NOTE: Trip shadow learning awaits sufficient event history."
  $SUDO systemctl start ghost-forecast-quality-v2.service || echo "NOTE: Forecast Quality awaits sufficient history."
  $SUDO systemctl start ghost-trip-quality-v32.service || echo "NOTE: Trip Quality awaits sufficient history."
fi
sleep 3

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

if $CONFIG_FUNNEL; then
  echo
  if ! command -v tailscale >/dev/null 2>&1; then
    echo "Tailscale is not installed. Core Tesla Intelligence Core is complete; install/connect Tailscale, then run:"
    echo "  sudo -u $INSTALL_USER $INSTALL_DIR/venv/bin/python -m ghost_tesla_ai.funnel_pin_setup"
    echo "  sudo systemctl enable --now ghost-tesla-ai-funnel-gateway.service"
    echo "  sudo tailscale funnel --bg http://127.0.0.1:8777"
  elif ! tailscale status >/dev/null 2>&1; then
    echo "Tailscale is installed but not connected. Run 'sudo tailscale up', then use the commands shown in docs/REMOTE_ACCESS.md."
  else
    $SUDO -u "$INSTALL_USER" env PYTHONPATH="$INSTALL_DIR" "$INSTALL_DIR/venv/bin/python" -m ghost_tesla_ai.funnel_pin_setup
    $SUDO systemctl enable --now ghost-tesla-ai-funnel-gateway.service
    $SUDO tailscale funnel --bg http://127.0.0.1:8777 || echo "WARN: Funnel could not be enabled automatically. See docs/REMOTE_ACCESS.md."
  fi
fi

IP="$(hostname -I 2>/dev/null | awk '{print $1}')"
echo
echo "===== VALIDATION ====="
if curl -fsS "http://127.0.0.1:${DASH_PORT}/api/health" >/dev/null; then echo "Dashboard/API : PASS"; else echo "Dashboard/API : STARTING (check: sudo journalctl -u ghost-tesla-ai-web -n 80)"; fi
$SUDO systemctl --no-pager --plain is-active ghost-tesla-ai-collector.service ghost-tesla-ai-web.service ghost-tesla-ai-intelligence.timer ghost-tesla-ai-neural.timer ghost-forecast-quality-v2.timer ghost-trip-quality-v32.timer ghost-trip-shadow.timer || true
for p in /forecast-quality /trip-quality /vehicle-sensors; do
  status="$(curl -s -o /dev/null -w '%{http_code}' "http://127.0.0.1:${DASH_PORT}$p" || true)"
  echo "Dashboard $p : HTTP $status"
done

echo
echo "============================================================"
echo " Tesla Intelligence Core installed"
echo " Dashboard : http://${IP:-localhost}:${DASH_PORT}"
echo " Status    : ghost-ai status"
echo " Config    : $ENV_FILE"
echo " Data      : $DATA_DIR"
echo "============================================================"
