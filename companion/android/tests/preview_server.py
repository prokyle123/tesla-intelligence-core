"""Run the core against synthetic parked telemetry for the Android emulator."""
import json
import time

from werkzeug.serving import run_simple

from ghost_tesla_ai import db, server


def main():
    server._system_status = lambda now=None: {"pi": {}, "network": {}}
    server._delta3_status = lambda now=None: {"ok": False}
    db.init_db()
    observed_at = int(time.time())
    for index in range(120):
        timestamp = observed_at - (119 - index) * 60
        pack = round(11.7 - index * 0.027, 2)
        db.insert_telemetry({
            "car_id": "DEMO", "source": "tessie_api", "ts": timestamp, "state": "online",
            "battery_level": 68, "battery_temp_c": pack, "outside_temp_c": 0.5,
            "inside_temp_c": max(4, pack - 1.5), "plugged_in": 1,
            "charging_state": "Stopped", "battery_heater_on": 0, "preconditioning": 0,
            "climate_on": 0, "speed_kmh": 0, "shift_state": "P", "charger_power_kw": 0,
            "charge_input_kw": 0, "charge_limit_soc": 80, "charger_voltage": 120,
            "raw_json": json.dumps({"state": {"timestamp": timestamp}}),
        })
    db.set_state("source", {"active": "tessie_api", "status": "connected", "at": observed_at})
    run_simple("127.0.0.1", 8766, server.app, threaded=True)


if __name__ == "__main__":
    main()
