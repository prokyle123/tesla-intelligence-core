#!/usr/bin/env bash
set -Eeuo pipefail

work="$(mktemp -d)"
server_pid=""
cleanup() {
  if [[ -n "$server_pid" ]]; then kill "$server_pid" 2>/dev/null || true; fi
  rm -rf -- "$work"
}
trap cleanup EXIT
cat >"$work/tic_mock.py" <<'PY'
from http.server import ThreadingHTTPServer, BaseHTTPRequestHandler
from pathlib import Path
import json, os, urllib.parse

ROOT = Path(os.environ["GITHUB_WORKSPACE"])
INDEX = (ROOT / "web/templates/index.html").read_bytes()

class Handler(BaseHTTPRequestHandler):
    def _json(self, obj, code=200):
        body = json.dumps(obj).encode()
        self.send_response(code)
        self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)

    def do_GET(self):
        path = urllib.parse.urlparse(self.path).path
        if path == "/":
            self.send_response(200)
            self.send_header("Content-Type", "text/html; charset=utf-8")
            self.send_header("Content-Length", str(len(INDEX)))
            self.end_headers()
            self.wfile.write(INDEX)
        elif path == "/api/health":
            self._json({"ok": True, "version": "ci-demo"})
        elif path == "/api/v3/overview":
            self._json({"version": "ci-demo", "readiness": {}, "events": {}})
        elif path == "/api/v3/events":
            self._json({"summary": {}, "routine": {}, "events": []})
        elif path == "/api/v3/winter":
            self._json({"status": "WAITING", "state": "WAITING", "score": None,
                        "score_available": False, "forecast": [], "timeline": [],
                        "action": "Synthetic preview. Waiting for vehicle telemetry."})
        elif path == "/api/status":
            self._json({"error": "ci demo intentionally omits runtime telemetry"}, 503)
        elif path.startswith("/api/v4/neural/"):
            self._json({"status": "idle", "ci_demo": True})
        else:
            self.send_error(404)

    def log_message(self, fmt, *args):
        super().log_message(fmt, *args)

ThreadingHTTPServer(("127.0.0.1", 8766), Handler).serve_forever()
PY

python3 "$work/tic_mock.py" >"$work/http.log" 2>&1 &
server_pid=$!
adb install -r companion/android/app/build/outputs/apk/debug/app-debug.apk
mkdir -p docs/images/companion

adb shell am force-stop com.ghost.tesla.mobile
adb shell am start -n com.ghost.tesla.mobile/.MainActivity --es tic_local http://10.0.2.2:8766 --es tic_view morning
for attempt in {1..30}; do
  if grep -q "GET /api/v3/winter" "$work/http.log"; then break; fi
  sleep 1
done
adb shell pidof com.ghost.tesla.mobile
grep -q "GET /api/v3/winter" "$work/http.log"
adb exec-out screencap -p > docs/images/companion/companion-v0.9.6-home.png

adb shell am force-stop com.ghost.tesla.mobile
adb shell am start -n com.ghost.tesla.mobile/.MainActivity --es tic_local http://10.0.2.2:8766 --es tic_view neural4
sleep 7
adb exec-out screencap -p > docs/images/companion/companion-v0.9.6-neural.png

adb shell am force-stop com.ghost.tesla.mobile
adb shell pm clear com.ghost.tesla.mobile
adb shell am start -n com.ghost.tesla.mobile/.MainActivity --ez tic_settings true
sleep 3
adb exec-out screencap -p > docs/images/companion/companion-v0.9.6-connector.png
