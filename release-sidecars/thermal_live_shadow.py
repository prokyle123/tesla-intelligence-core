"""Prospective thermal calibration. Reads the forecast ledger and writes only the shadow sidecar."""
from __future__ import annotations

import argparse
from collections import Counter
import contextlib
import json
import math
from pathlib import Path
import sqlite3
import statistics
import time

ROOT = Path(__file__).resolve().parents[1]
DB = Path("/var/lib/ghost-tesla-ai/ghost_ai.sqlite3")
SHADOW = ROOT / "private/thermal-live-shadow-v1.sqlite3"
VERSION = "thermal-shadow-v2"
DAY = 86400
MODES = ("parked_charging_passive", "parked_charge_complete_passive", "parked_conditional", "parked_stopped_passive")
MIN_WINDOWS = 20
MIN_DAYS = 7
MIN_SESSIONS = 10
SCHEMA = """
CREATE TABLE IF NOT EXISTS thermal_observed_outcomes (
    forecast_id INTEGER PRIMARY KEY, car_id TEXT NOT NULL, horizon REAL NOT NULL,
    mode TEXT NOT NULL, source TEXT NOT NULL, band TEXT NOT NULL,
    issued_at REAL NOT NULL, target_at REAL NOT NULL, actual_at REAL NOT NULL,
    learned_at REAL NOT NULL, residual_f REAL NOT NULL);
CREATE INDEX IF NOT EXISTS thermal_outcomes_group ON thermal_observed_outcomes
    (car_id,mode,source,horizon,issued_at);
CREATE TABLE IF NOT EXISTS thermal_shadow_v2 (
    forecast_id INTEGER PRIMARY KEY, car_id TEXT NOT NULL, horizon REAL NOT NULL,
    mode TEXT NOT NULL, source TEXT NOT NULL, band TEXT NOT NULL, version TEXT NOT NULL,
    issued_at REAL NOT NULL, target_at REAL NOT NULL, frozen_at REAL NOT NULL,
    observed_at REAL NOT NULL, original_f REAL NOT NULL, original_low_f REAL, original_high_f REAL,
    corrected_f REAL NOT NULL, corrected_low_f REAL, corrected_high_f REAL,
    history_windows INTEGER NOT NULL, history_days INTEGER NOT NULL, session_start REAL,
    actual_f REAL, actual_at REAL, status TEXT NOT NULL DEFAULT 'PENDING');
CREATE TABLE IF NOT EXISTS thermal_shadow_assessment (
    mode TEXT NOT NULL, source TEXT NOT NULL, horizon REAL NOT NULL, band TEXT NOT NULL,
    version TEXT NOT NULL, assessed_at REAL NOT NULL, report TEXT NOT NULL,
    PRIMARY KEY(mode,source,horizon,band,version));
"""


def temp_band(celsius):
    if celsius is None or not math.isfinite(celsius):
        return "unknown"
    return "below_20f" if celsius < -20/3 else "20_to_32f" if celsius < 0 else "above_freezing"


def nonoverlap(rows):
    end = -math.inf
    for row in sorted(rows, key=lambda item: (item["issued_at"], item["forecast_id"])):
        if row["issued_at"] >= end:
            yield row
            end = row["target_at"]


def supported(row, mode):
    charge = str(row["charging_state"]).lower()
    states = {
        "parked_charging_passive": {"charging"},
        "parked_charge_complete_passive": {"complete", "completed"},
        "parked_conditional": {"disconnected"},
        "parked_stopped_passive": {"stopped"},
    }
    return (row["source"] == "tessie_api" and row["shift_state"] == "P"
            and row["speed_kmh"] is not None and abs(row["speed_kmh"]) < 2
            and all(row[key] == 0 for key in ("climate_on", "preconditioning", "battery_heater_on"))
            and charge in states.get(mode, set())
            and (mode != "parked_stopped_passive" or (
                row["plugged_in"] == 1 and str(row["state"] or "").lower() in ("online", "awake")
                and all(row[key] is not None and abs(row[key]) <= .15
                        for key in ("charge_input_kw", "charger_power_kw")))))


def telemetry(con, car, start, end):
    return con.execute("""SELECT ts,source,shift_state,speed_kmh,charging_state,
                           climate_on,preconditioning,battery_heater_on,outside_temp_c,plugged_in,state,charge_input_kw,charger_power_kw
        FROM telemetry WHERE car_id=? AND ts BETWEEN ? AND ? ORDER BY ts DESC""",
        (car, start, end))


def interval_valid(con, forecast):
    first = forecast["observed_at"]
    last = forecast["actual_at"]
    if last is None or last < first:
        return False
    rows = list(telemetry(con, forecast["car_id"], first, last))
    return (bool(rows) and rows[0]["ts"] == last and rows[-1]["ts"] == first
            and all(supported(row, forecast["mode"]) for row in rows)
            and all(0 < a["ts"] - b["ts"] <= 300 for a, b in zip(rows, rows[1:])))


def session_start(con, forecast):
    end = forecast["observed_at"]
    previous = end
    for row in telemetry(con, forecast["car_id"], end - 2 * DAY, end):
        if previous - row["ts"] > 300 or not supported(row, forecast["mode"]):
            return previous if previous < end else None
        previous = row["ts"]
    # A sample exactly at the lookback boundary does not identify a transition.
    return None


def calibrate(side, row, band, now):
    history = list(nonoverlap(side.execute("""SELECT * FROM thermal_observed_outcomes
         WHERE car_id=? AND mode=? AND source=? AND horizon=? AND band=?
           AND issued_at>=? AND max(target_at,actual_at,learned_at)<=?""",
         (row["car_id"], row["mode"], row["source"], row["horizon"], band, now - 45*DAY, now))))
    days = len({int(x["issued_at"] // DAY) for x in history})
    if len(history) < MIN_WINDOWS or days < MIN_DAYS or band == "unknown":
        return 0.0, None, len(history), days
    residuals = [item["residual_f"] for item in history]
    correction = max(-8.0, min(8.0, statistics.median(residuals)))
    deviations = sorted(abs(value-correction) for value in residuals)
    width = deviations[min(len(deviations)-1, math.ceil(.9*(len(deviations)+1))-1)]
    return correction, width, len(history), days


def assess(rows):
    frozen = [r for r in rows if r["status"] == "SCORED" and r["corrected_low_f"] is not None]
    windows = list(nonoverlap(frozen))
    days = len({int(r["issued_at"] // DAY) for r in windows})
    sessions = len({(r["car_id"], r["session_start"]) for r in windows if r["session_start"] is not None})
    report = {"windows": len(windows), "days": days, "sessions": sessions, "state": "collecting"}
    if not windows:
        return report
    original = [r["original_f"] - r["actual_f"] for r in windows]
    corrected = [r["corrected_f"] - r["actual_f"] for r in windows]
    mae = statistics.mean(map(abs, corrected))
    baseline = statistics.mean(map(abs, original))
    bias = statistics.mean(corrected)
    coverage = statistics.mean(r["corrected_low_f"] <= r["actual_f"] <= r["corrected_high_f"] for r in windows)
    report.update(original_mae=baseline, corrected_mae=mae, bias=bias, coverage=coverage)
    if len(windows) >= MIN_WINDOWS and days >= MIN_DAYS and sessions >= MIN_SESSIONS:
        report["state"] = ("qualified_shadow" if mae < .95 * baseline and abs(bias) <= 1.5 and coverage >= .8
                           else "review_degradation")
    return report


def cycle(primary, sidecar, now):
    with contextlib.closing(sqlite3.connect(primary.as_uri()+"?mode=ro", uri=True, timeout=5)) as live,             contextlib.closing(sqlite3.connect(sidecar, timeout=5)) as side:
        live.row_factory = side.row_factory = sqlite3.Row
        live.execute("PRAGMA query_only=ON")
        live.execute("BEGIN")
        side.executescript(SCHEMA)
        side.execute("BEGIN IMMEDIATE")
        recent = live.execute("""SELECT f.*, t.source AS telemetry_source, t.outside_temp_c
            FROM winter_intelligence_forecasts f
            LEFT JOIN telemetry t ON t.id=(SELECT id FROM telemetry INDEXED BY idx_telemetry_car_ts WHERE car_id=f.car_id
                    AND ts=f.observed_at AND source='tessie_api' ORDER BY id DESC LIMIT 1)
            WHERE f.horizon IN (3,6) AND f.mode IN (?,?,?,?)
              AND f.issued_at>=? ORDER BY f.issued_at""", (*MODES, now-45*DAY)).fetchall()
        available = {r["id"]: r for r in recent}
        for table in ("shadow_forecasts", "thermal_shadow_v2"):
            if not side.execute("SELECT 1 FROM sqlite_master WHERE name=?", (table,)).fetchone():
                continue
            for frozen in side.execute(f"SELECT * FROM {table} WHERE status='PENDING'").fetchall():
                row = available.get(frozen["forecast_id"])
                if row is None:
                    row = live.execute("SELECT * FROM winter_intelligence_forecasts WHERE id=?",
                                       (frozen["forecast_id"],)).fetchone()
                if row is None or row["status"] == "PENDING":
                    continue
                if any(row[key] != frozen[key] for key in ("car_id","horizon","issued_at","target_at"))                         or row["predicted_f"] != frozen["original_f"] or (
                            table == "thermal_shadow_v2" and any(row[key] != frozen[key]
                                                                 for key in ("mode","source","observed_at"))):
                    status = "SOURCE_CHANGED"
                elif row["status"] == "SCORED" and table == "thermal_shadow_v2" and not interval_valid(live, row):
                    status = "CONTEXT_CHANGED_OR_GAP"
                else:
                    status = row["status"]
                side.execute(f"UPDATE {table} SET actual_f=?,status=? WHERE forecast_id=?",
                             (row["actual_f"] if status == "SCORED" else None, status, frozen["forecast_id"]))
                if table == "thermal_shadow_v2" and status == "SCORED":
                    side.execute("UPDATE thermal_shadow_v2 SET actual_at=? WHERE forecast_id=?",
                                 (row["actual_at"], frozen["forecast_id"]))
        known = {r[0] for r in side.execute("SELECT forecast_id FROM thermal_observed_outcomes")}
        # Recorded availability is the first time this process sees the resolved
        # outcome. Historical rows do not inherit fabricated resolution times.
        for row in recent:
            if (row["id"] in known or row["status"] != "SCORED" or row["actual_f"] is None
                    or row["actual_at"] is None or max(row["target_at"],row["actual_at"]) > now
                    or row["telemetry_source"] != "tessie_api"):
                continue
            band = temp_band(row["outside_temp_c"])
            # Existing scorer verifies the passive window. Reject earlier
            # mixed-source rows if the endpoints no longer corroborate it.
            start = next(telemetry(live,row["car_id"],row["observed_at"],row["observed_at"]), None)
            end = next(telemetry(live,row["car_id"],row["actual_at"],row["actual_at"]), None)
            if start is None or end is None or not supported(start,row["mode"]) or not supported(end,row["mode"]):
                band = "unknown"
            side.execute("INSERT INTO thermal_observed_outcomes VALUES (?,?,?,?,?,?,?,?,?,?,?)",
                         (row["id"],row["car_id"],row["horizon"],row["mode"],row["source"],
                          band,row["issued_at"],row["target_at"],
                          row["actual_at"],now,row["actual_f"]-row["predicted_f"]))
        captured = 0
        for row in recent:
            if (row["status"] != "PENDING" or row["actual_f"] is not None or row["target_at"] <= now
                    or not 0 <= now-row["issued_at"] <= 900 or row["telemetry_source"] != "tessie_api"):
                continue
            end = side.execute("""SELECT max(target_at) FROM thermal_shadow_v2
                  WHERE car_id=? AND mode=? AND source=? AND horizon=?""",
                  (row["car_id"],row["mode"],row["source"],row["horizon"])).fetchone()[0]
            if end is not None and row["issued_at"] < end:
                continue
            band = temp_band(row["outside_temp_c"])
            delta,width,count,days = calibrate(side,row,band,now)
            corrected = row["predicted_f"]+delta
            side.execute("""INSERT OR IGNORE INTO thermal_shadow_v2(
                  forecast_id,car_id,horizon,mode,source,band,version,issued_at,target_at,frozen_at,observed_at,
                  original_f,original_low_f,original_high_f,corrected_f,corrected_low_f,corrected_high_f,
                  history_windows,history_days,session_start) VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)""",
                  (row["id"],row["car_id"],row["horizon"],row["mode"],row["source"],band,VERSION,
                   row["issued_at"],row["target_at"],now,row["observed_at"],
                   row["predicted_f"],row["low_f"],row["high_f"],corrected,
                   None if width is None else corrected-width,None if width is None else corrected+width,
                   count,days,session_start(live,row)))
            captured += 1
        groups = {}
        for row in side.execute("SELECT * FROM thermal_shadow_v2 WHERE version=? AND frozen_at>=?",
                                (VERSION,now-45*DAY)):
            key = (row["mode"],row["source"],row["horizon"],row["band"],VERSION)
            groups.setdefault(key,[]).append(row)
        states = Counter()
        for key, rows in groups.items():
            report = assess(rows)
            states[report["state"]] += 1
            side.execute("INSERT OR REPLACE INTO thermal_shadow_assessment VALUES (?,?,?,?,?,?,?)",
                         (*key, now, json.dumps(report)))
        side.commit()
        return {"version":VERSION,"captured":captured,"groups":dict(states)}


if __name__ == "__main__":
    parser = argparse.ArgumentParser()
    parser.add_argument("--db", type=Path, default=DB)
    parser.add_argument("--shadow", type=Path, default=SHADOW)
    options = parser.parse_args()
    now = time.time()
    print(json.dumps(cycle(options.db.resolve(), options.shadow.resolve(), now)))
    try:
        import pack_hybrid_shadow
        print(json.dumps({"pack_hybrid": pack_hybrid_shadow.run(options.db.resolve(), options.shadow.resolve(), now)}))
    except Exception as exc:
        # Do not stop passive thermal collection or log vehicle identifiers.
        print(json.dumps({"pack_hybrid": {"status":"error","type":type(exc).__name__}}))
