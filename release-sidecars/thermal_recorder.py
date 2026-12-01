#!/usr/bin/env python3
"""GHOST passive-thermal forecast recorder, v1.

Reads the existing loopback winter API and production telemetry in SQLite
read-only mode. All writes are limited to this tool's own SQLite database.
No model imports, no changes to the GHOST application or dashboard.
"""
import argparse
import collections
import datetime as dt
import json
import math
import os
import sqlite3
import sys
import time
import urllib.request
import urllib.error
from pathlib import Path

API = os.environ.get("GHOST_WINTER_API", "http://127.0.0.1:8766/api/v3/winter")
TELEMETRY_DB = os.environ.get("GHOST_AI_DB", "/var/lib/ghost-tesla-ai/ghost_ai.sqlite3")
LOCAL_DB = Path(os.environ.get("GHOST_CALIBRATION_DIR", "/var/lib/ghost-tesla-ai/calibration")) / "forecast_observations.sqlite3"
VALID_MODES = {"unplugged_passive", "charging_passive", "charge_complete_passive", "stopped_passive"}
GRACE_S = 25 * 60
OBS_TOLERANCE_S = 10 * 60
MAX_GAP_S = 20 * 60


def finite(value):
    try:
        value = float(value)
        return value if math.isfinite(value) else None
    except (TypeError, ValueError):
        return None


def raw_flag(value):
    if value is None:
        return None
    if isinstance(value, bool):
        return value
    if isinstance(value, (int, float)) and value in (0, 1):
        return bool(value)
    if isinstance(value, str):
        if value.strip().lower() in ("1", "true", "yes", "on"):
            return True
        if value.strip().lower() in ("0", "false", "no", "off"):
            return False
    return None


def fetch_winter():
    request = urllib.request.Request(API, headers={"Accept": "application/json", "Cache-Control": "no-cache", "User-Agent": "GHOST-Thermal-Range-Recorder/1.0"})
    with urllib.request.urlopen(request, timeout=20) as response:
        if response.status != 200:
            raise RuntimeError(f"Winter API HTTP {response.status}")
        body = response.read(3_000_001)
        if len(body) > 3_000_000:
            raise RuntimeError("Winter API response exceeds safe size")
    data = json.loads(body)
    if not isinstance(data, dict):
        raise RuntimeError("Winter API response is not a JSON object")
    return data


def read_telemetry():
    uri = "file:" + TELEMETRY_DB + "?mode=ro"
    db = sqlite3.connect(uri, uri=True, timeout=10)
    db.row_factory = sqlite3.Row
    db.execute("PRAGMA query_only=ON")
    return db


def last_telemetry(db, payload):
    return db.execute("SELECT car_id,ts,shift_state,speed_kmh,climate_on,preconditioning,battery_heater_on,plugged_in,charging_state,state,source,charge_input_kw,charger_power_kw FROM telemetry WHERE car_id=? AND ts=? ORDER BY id DESC LIMIT 1",
                      (payload.get("source_car_id"), payload.get("source_observed_at"))).fetchone()


def stationary_passive(row, mode):
    """Conservative scenario compatibility; unknown fields do not pass."""
    if row is None or mode not in VALID_MODES:
        return False, "unknown vehicle or scenario"
    if str(row["shift_state"] or "").strip().upper() != "P":
        return False, "shift not confirmed Park"
    speed = finite(row["speed_kmh"])
    if speed is None or abs(speed) > 2:
        return False, "speed missing or indicates movement"
    if str(row["state"] or "").strip().lower() in ("driving", "drive"):
        return False, "vehicle marked driving"
    for key in ("climate_on", "preconditioning", "battery_heater_on"):
        if raw_flag(row[key]) is not False:
            return False, f"{key} active or unknown"
    plugged = raw_flag(row["plugged_in"])
    charge = str(row["charging_state"] or "").strip().lower()
    if mode == "unplugged_passive":
        if plugged is not False or charge == "charging":
            return False, "unplugged scenario changed"
    elif mode == "charging_passive":
        if plugged is not True or charge != "charging":
            return False, "charging scenario changed"
    elif mode == "charge_complete_passive":
        if plugged is not True or charge != "complete":
            return False, "charge-complete scenario changed"
    elif mode == "stopped_passive":
        if plugged is not True or charge != "stopped":
            return False, "connected stopped scenario changed"
        if (row["source"] != "tessie_api" or str(row["state"]).strip().lower() not in ("awake", "online")
                or any((p := finite(row[k])) is None or abs(p) > .15 for k in ("charge_input_kw", "charger_power_kw"))):
            return False, "connected stopped power or Tesla source unverified"
    return True, "passive conditions confirmed"


def candidates(data, now, latest):
    kind = data.get("parked_scenario_kind")
    if data.get("parked_scenario_active") is not True or kind not in VALID_MODES:
        return [], "GHOST is not showing a passive parked scenario"
    issue = finite(data.get("generated_at"))
    if issue is None or abs(now - issue) > 600:
        return [], "winter API snapshot has missing/stale generation time"
    latest_ts = finite(latest["ts"]) if latest is not None else None
    if latest_ts is None or not (0 <= issue - latest_ts <= 600):
        return [], "Tesla telemetry is stale or missing"
    good, detail = stationary_passive(latest, kind)
    if not good:
        return [], f"latest Tesla row does not match {kind}: {detail}"
    car_id = str(latest["car_id"] or "")
    if not car_id:
        return [], "missing vehicle identifier"
    bucket = int(issue // 3600) * 3600
    cards = {}
    for point in data.get("forecast", []):
        if not isinstance(point, dict):
            continue
        hour = finite(point.get("hours"))
        if hour in (1.0, 3.0, 6.0):
            cards[f"h{int(hour)}"] = point
    if isinstance(data.get("coldest"), dict):
        cards["coldest12"] = data["coldest"]
    observations = []
    for key in ("h1", "h3", "h6", "coldest12"):
        p = cards.get(key)
        if p is None:
            continue
        target = finite(p.get("target_ts"))
        pred = finite(p.get("pack_f"))
        if target is None or pred is None:
            continue
        horizon = {"h1": 1, "h3": 3, "h6": 6}.get(key)
        if horizon is not None and abs(target - (issue + horizon * 3600)) > 15 * 60:
            continue
        if key == "coldest12" and not (issue <= target <= issue + 12 * 3600):
            continue
        declared_mode = str(p.get("prediction_mode") or "")
        expected_mode = {"unplugged_passive": "parked_conditional", "charging_passive": "parked_charging_passive", "charge_complete_passive": "parked_charge_complete_passive", "stopped_passive": "parked_stopped_passive"}[kind]
        if declared_mode != expected_mode:
            continue
        observations.append(dict(issue_hour=bucket, issued_at=issue, car_id=car_id, scenario=kind,
                                 label=key, target_ts=target, window_end=issue + (12 * 3600 if horizon is None else horizon * 3600),
                                 predicted_f=pred, outside_f=finite(p.get("outside_f")), prediction_mode=declared_mode,
                                 forecast_source=str(p.get("source") or "")[:300]))
    return observations, "eligible passive scenario" if observations else "no eligible conditional thermal cards"


SCHEMA = """
CREATE TABLE IF NOT EXISTS observations (
    id INTEGER PRIMARY KEY,
    issue_hour INTEGER NOT NULL,
    issued_at REAL NOT NULL,
    car_id TEXT NOT NULL,
    scenario TEXT NOT NULL,
    label TEXT NOT NULL,
    target_ts REAL NOT NULL,
    window_end REAL NOT NULL,
    predicted_f REAL NOT NULL,
    outside_f REAL,
    prediction_mode TEXT NOT NULL,
    forecast_source TEXT NOT NULL,
    status TEXT NOT NULL DEFAULT 'PENDING',
    actual_f REAL,
    signed_error_f REAL,
    scored_at REAL,
    reason TEXT,
    UNIQUE(issue_hour, car_id, scenario, label)
);
CREATE INDEX IF NOT EXISTS observations_due ON observations(status,window_end);
"""


def local_connection():
    LOCAL_DB.parent.mkdir(parents=True, exist_ok=True)
    db = sqlite3.connect(str(LOCAL_DB), timeout=15)
    db.row_factory = sqlite3.Row
    try:
        with db:
            db.execute("BEGIN IMMEDIATE")
            create_table, _, create_index = SCHEMA.partition(";")
            if db.execute("SELECT 1 FROM sqlite_schema WHERE name='observations'").fetchone():
                old_unique = False
                for index in db.execute("PRAGMA index_list('observations')"):
                    columns = db.execute("SELECT name FROM pragma_index_info(?) ORDER BY seqno",
                                         (index["name"],)).fetchall()
                    old_unique |= bool(index["unique"]) and [row[0] for row in columns] == [
                        "issue_hour", "car_id", "label"]
                if old_unique:
                    # Keep original observation IDs for V5 research references.
                    # DDL, history copy and index rebuild commit together.
                    db.execute("ALTER TABLE observations RENAME TO observations_v51_legacy")
                    db.execute(create_table)
                    db.execute("INSERT INTO observations SELECT * FROM observations_v51_legacy ORDER BY id")
                    db.execute("DROP TABLE observations_v51_legacy")
            else:
                db.execute(create_table)
            db.execute(create_index)
        return db
    except BaseException:
        db.close()
        raise


def probe():
    payload = fetch_winter()
    with read_telemetry() as db:
        latest = last_telemetry(db, payload)
    candidate_rows, reason = candidates(payload, time.time(), latest)
    print(f"Winter API reachable: YES; parked scenario: {payload.get('parked_scenario_kind')}")
    print(f"Candidate cards currently eligible: {len(candidate_rows)} ({reason})")
    for r in candidate_rows:
        print(f"  {r['label']}: {r['predicted_f']:.1f} F; target {dt.datetime.fromtimestamp(r['target_ts']).isoformat(timespec='minutes')}")
    print("Read-only probe complete; no recorder database created.")


def capture():
    payload = fetch_winter()
    with read_telemetry() as source:
        latest = last_telemetry(source, payload)
    incoming, reason = candidates(payload, time.time(), latest)
    if not incoming:
        print(f"CAPTURE SKIPPED: {reason}")
        return 0
    with local_connection() as store:
        inserted = store_issue(store, incoming)
    print(f"CAPTURE: {inserted} new forecast point(s), {len(incoming)-inserted} already recorded; scenario={incoming[0]['scenario']}")
    return inserted


def store_issue(store, incoming):
    first = incoming[0]
    with store:
        store.execute("BEGIN IMMEDIATE")
        if first["scenario"] == "stopped_passive":
            # A later request in the same hour must never backfill an older
            # partial issue using cards from a different forecast snapshot.
            if (len(incoming) != 4 or len({r["forecast_source"] for r in incoming}) != 1
                    or not first["forecast_source"]):
                raise ValueError("stopped forecast has incomplete or mixed-source cards")
            if store.execute("""SELECT 1 FROM observations
                    WHERE issue_hour=:issue_hour AND car_id=:car_id AND scenario=:scenario LIMIT 1""",
                             first).fetchone():
                return 0
        before = store.total_changes
        store.executemany("""INSERT INTO observations
            (issue_hour,issued_at,car_id,scenario,label,target_ts,window_end,predicted_f,outside_f,prediction_mode,forecast_source)
            VALUES (:issue_hour,:issued_at,:car_id,:scenario,:label,:target_ts,:window_end,:predicted_f,:outside_f,:prediction_mode,:forecast_source)
            ON CONFLICT(issue_hour,car_id,scenario,label) DO NOTHING""", incoming)
        return store.total_changes - before


def evaluate(row, source):
    """Score ONLY if the entire observed path matches the assumed passive scenario."""
    started = float(row["issued_at"])
    ended = float(row["window_end"])
    telemetry = source.execute("""SELECT ts,battery_temp_c,shift_state,speed_kmh,climate_on,preconditioning,
                         battery_heater_on,plugged_in,charging_state,state,source,charge_input_kw,charger_power_kw
                         FROM telemetry WHERE car_id=? AND ts BETWEEN ? AND ? ORDER BY ts""",
                         (row["car_id"], started-OBS_TOLERANCE_S, ended+OBS_TOLERANCE_S)).fetchall()
    if not telemetry:
        return "REJECTED", None, "no observed Tesla telemetry"
    if row["scenario"] == "stopped_passive":
        eligible = [point for point in telemetry if point["ts"] <= started]
        if not eligible:
            return "REJECTED", None, "no starting sample at or before forecast issue"
        near_start = eligible[-1]
    else:
        near_start = min(telemetry, key=lambda x: abs(x["ts"]-started))
    near_end = min(telemetry, key=lambda x: abs(x["ts"]-ended))
    if abs(near_start["ts"]-started)>OBS_TOLERANCE_S or abs(near_end["ts"]-ended)>OBS_TOLERANCE_S:
        return "REJECTED", None, "missing observation near issue or target/end"
    path = [r for r in telemetry if near_start["ts"] <= r["ts"] <= near_end["ts"]]
    if len(path) < 3:
        return "REJECTED", None, "too few observations to establish continuity"
    for a,b in zip(path,path[1:]):
        if float(b["ts"])-float(a["ts"]) > MAX_GAP_S:
            return "REJECTED", None, "telemetry gap over 20 minutes"
    for r in path:
        good, reason = stationary_passive(r,row["scenario"])
        if not good:
            return "REJECTED", None, reason
        if finite(r["battery_temp_c"]) is None:
            return "REJECTED", None, "missing pack temperature within validation window"
    if row["label"] == "coldest12":
        actual = min(float(r["battery_temp_c"])*1.8+32 for r in path)
    else:
        actual = float(near_end["battery_temp_c"])*1.8+32
    return "SCORED", round(actual,3), "verified passive path; measured pack temperature"


def resolve():
    if not LOCAL_DB.is_file():
        print("RESOLVE: recorder database not created yet")
        return
    now=time.time()
    with local_connection() as store, read_telemetry() as source:
        pending=store.execute("SELECT * FROM observations WHERE status='PENDING' AND window_end+? <= ? ORDER BY window_end LIMIT 500", (GRACE_S, now)).fetchall()
        totals=collections.Counter()
        for row in pending:
            status,actual,reason=evaluate(row,source)
            err=None if actual is None else round(actual-float(row["predicted_f"]),3)
            store.execute("UPDATE observations SET status=?,actual_f=?,signed_error_f=?,scored_at=?,reason=? WHERE id=? AND status='PENDING'",
                          (status,actual,err,now,reason,row["id"]))
            totals[status]+=1
        store.commit()
    print(f"RESOLVE: {len(pending)} due; "+", ".join(f"{k}={v}" for k,v in sorted(totals.items())))


def percentile(values, frac):
    a=sorted(values)
    if not a:return None
    i=max(0,math.ceil(frac*len(a))-1)
    return a[i]


def calibration(rows):
    """Day-blocked chronological holdout; intentionally demanding before publication."""
    if len(rows)<100:return "COLLECTING",None,"fewer than 100 individually scored forecasts"
    days=sorted({dt.datetime.fromtimestamp(float(r["issued_at"])).date().isoformat() for r in rows})
    if len(days)<20:return "COLLECTING",None,f"only {len(days)} distinct days (20 required)"
    split=max(1,int(len(days)*.75))
    train_days=set(days[:split]); test_days=set(days[split:])
    train=[abs(float(r["signed_error_f"])) for r in rows if dt.datetime.fromtimestamp(float(r["issued_at"])).date().isoformat() in train_days]
    test=[abs(float(r["signed_error_f"])) for r in rows if dt.datetime.fromtimestamp(float(r["issued_at"])).date().isoformat() in test_days]
    if len(train)<60 or len(test)<25 or len(test_days)<5:
        return "COLLECTING",None,f"day-blocked split train={len(train)}, test={len(test)}, test days={len(test_days)}"
    q=percentile(train,.90)
    coverage=sum(x<=q for x in test)/len(test)
    if coverage<.8:
        return "NEEDS_REVIEW",q,f"90th-percentile training error ±{q:.1f} F; later-day holdout coverage {coverage:.0%} (below 80%)"
    return "REVIEW_READY",q,f"candidate 90th-percentile absolute error ±{q:.1f} F; holdout coverage {coverage:.0%} on {len(test_days)} later days; NOT automatically published"


def report():
    if not LOCAL_DB.exists():
        print("No forecasts captured yet. Recorder database will be created at first eligible capture.")
        return
    with sqlite3.connect(str(LOCAL_DB)) as db:
        db.row_factory=sqlite3.Row
        print("=== GHOST PASSIVE THERMAL RANGE RECORDER ===")
        for r in db.execute("SELECT status,COUNT(*) AS n FROM observations GROUP BY status ORDER BY status"):
            print(f"{r['status']}: {r['n']}")
        groups=db.execute("SELECT scenario,label,COUNT(*) AS n FROM observations WHERE status='SCORED' GROUP BY scenario,label ORDER BY scenario,label").fetchall()
        if not groups:print("No validated forecast errors yet; estimated-range fields should remain blank.")
        for g in groups:
            rows=db.execute("SELECT issued_at,signed_error_f FROM observations WHERE status='SCORED' AND scenario=? AND label=? ORDER BY issued_at",(g['scenario'],g['label'])).fetchall()
            error=[abs(float(r["signed_error_f"])) for r in rows]
            days=len(set(dt.datetime.fromtimestamp(float(r["issued_at"])).date().isoformat() for r in rows))
            state,q,msg=calibration(rows)
            print(f"{g['scenario']} / {g['label']}: {len(rows)} scored, {days} days; observed MAE={sum(error)/len(error):.2f} F; {state}: {msg}")
        print("Any provisional intervals require independent review and a separate UI integration. This tool never modifies winter forecasts.")


def selftest():
    sample=dict(shift_state="P",speed_kmh=0,climate_on=0,preconditioning=0,battery_heater_on=0,plugged_in=0,charging_state="Disconnected",state="online")
    assert stationary_passive(sample,"unplugged_passive")[0]
    for field in ("climate_on","preconditioning","battery_heater_on"):
        variant=dict(sample);variant[field]=1
        assert not stationary_passive(variant,"unplugged_passive")[0]
        variant[field]=None
        assert not stationary_passive(variant,"unplugged_passive")[0]
    variant=dict(sample,shift_state="D")
    assert not stationary_passive(variant,"unplugged_passive")[0]
    variant=dict(sample,speed_kmh=50)
    assert not stationary_passive(variant,"unplugged_passive")[0]
    variant=dict(sample,plugged_in=1,charging_state="charging")
    assert stationary_passive(variant,"charging_passive")[0]
    assert not stationary_passive(variant,"unplugged_passive")[0]
    variant["charging_state"]="Complete"
    assert stationary_passive(variant,"charge_complete_passive")[0]
    assert percentile([1,2,3,4,5,6,7,8,9,10],.9)==9
    print("SELFTEST PASS: scenarios, climate/heater exclusion, movement exclusion, charging separation and quantile logic")


def main():
    p=argparse.ArgumentParser(description="Separate passive parked-temperature forecast recorder")
    p.add_argument("command",choices=["probe","capture","resolve","report","run","selftest"])
    args=p.parse_args()
    if args.command=="selftest":selftest()
    elif args.command=="probe":probe()
    elif args.command=="capture":capture()
    elif args.command=="resolve":resolve()
    elif args.command=="report":report()
    elif args.command=="run":
        # Always try to resolve existing forecasts even if the API is offline.
        try:resolve()
        except Exception as exc:print(f"RESOLVE ERROR: {type(exc).__name__}: {exc}",file=sys.stderr)
        try:capture()
        except Exception as exc:
            print(f"CAPTURE ERROR: {type(exc).__name__}: {exc}",file=sys.stderr)
            raise


if __name__=="__main__":
    try:main()
    except (sqlite3.Error,urllib.error.URLError,RuntimeError,ValueError,OSError) as exc:
        print(f"Recorder error: {type(exc).__name__}: {exc}",file=sys.stderr)
        sys.exit(1)
