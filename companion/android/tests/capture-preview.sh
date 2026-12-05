#!/usr/bin/env bash
set -Eeuo pipefail

work="$(mktemp -d)"
server_pid=""
cleanup() {
  code=$?
  if ((code != 0)); then tail -60 "$work/http.log" >&2 || true; fi
  if [[ -n "$server_pid" ]]; then kill "$server_pid" 2>/dev/null || true; fi
  rm -rf -- "$work"
}
trap cleanup EXIT
mkdir -p "$work/data" "$work/lab"
env PYTHONPATH="$PWD" GHOST_AI_ENV_FILE=/dev/null GHOST_AI_DATA_DIR="$work/data" \
  GHOST_RESEARCH_LAB_STATE="$work/lab" WEATHER_ENABLED=false EXPECTED_DEPARTURE=06:00 \
  python3 companion/android/tests/preview_server.py >"$work/http.log" 2>&1 &
server_pid=$!
for _ in {1..30}; do
  if curl -fsS http://127.0.0.1:8766/api/health >/dev/null 2>&1; then break; fi
  sleep 1
done
curl -fsS http://127.0.0.1:8766/api/health >/dev/null
adb install -r companion/android/app/build/outputs/apk/debug/app-debug.apk
mkdir -p docs/images/companion

app=com.ghost.tesla.mobile
render() {
  local view="$1" heading="$2" destination="$3" xml
  adb shell am force-stop "$app"
  adb shell am start -W -n "$app/.MainActivity" --es tic_local http://10.0.2.2:8766 --es tic_view "$view"
  for _ in {1..12}; do
    if adb shell uiautomator dump /sdcard/tesla-preview.xml > /dev/null &&
       xml="$(adb exec-out cat /sdcard/tesla-preview.xml)" &&
       grep -Eiq "$heading" <<<"$xml"; then
      adb exec-out screencap -p > "$destination"
      return
    fi
    sleep 2
  done
  echo "Android WebView did not render the expected panel for $view." >&2
  return 1
}
render morning 'CURRENT WINTER|WINTER READINESS' docs/images/companion/companion-v0.9.6-home.png
# The neural panel animates continuously, so UIAutomator may never report idle.
adb shell am force-stop "$app"
adb shell am start -W -n "$app/.MainActivity" --es tic_local http://10.0.2.2:8766 --es tic_view neural4
for _ in {1..30}; do
  if grep -Eq 'GET /\?companion=1&view=neural4 HTTP/1.1" 200' "$work/http.log" &&
     grep -Fq 'GET /api/v4/neural/status HTTP/1.1" 200' "$work/http.log"; then
    break
  fi
  sleep 1
done
grep -Eq 'GET /\?companion=1&view=neural4 HTTP/1.1" 200' "$work/http.log"
grep -Fq 'GET /api/v4/neural/status HTTP/1.1" 200' "$work/http.log"
adb shell pidof "$app"
sleep 5
adb exec-out screencap -p > docs/images/companion/companion-v0.9.6-neural.png
