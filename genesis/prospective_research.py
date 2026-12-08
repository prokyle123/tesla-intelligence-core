import json
import math
import os
import sqlite3
import sys
import time
from collections import defaultdict
from pathlib import Path

import scientific_memory as memory
import scientific_reasoning as reasoning

ROOT = Path.home() / ".local/share/ghost-genesis"
SOURCE = Path("/var/lib/ghost-tesla-ai/ghost_ai.sqlite3")
REPORT = ROOT / "prospective-research.json"

DAY = 86400
POLICY = "genesis-prospective-v1"

PLAN = "prospective_plan_v1"
FORECAST = "prospective_forecast_v1"
OUTCOME = "prospective_outcome_v1"

FIELDS = {
    "battery_thermal": "battery_temp_c",
    "cabin_thermal": "inside_temp_c"
}

def records(db, kind):
    for identity, checksum, payload in db.execute(
        "SELECT identity,sha256,payload FROM evidence WHERE kind=?",
        (kind,)
    ):
        if memory.digest(payload) != checksum:
            raise ValueError("Evidence integrity failure")
        yield identity, json.loads(payload)

def exists(db, kind, identity):
    return db.execute(
        "SELECT 1 FROM evidence WHERE kind=? AND identity=? LIMIT 1",
        (kind, identity)
    ).fetchone() is not None

def plan_experiments(db):
    selected = {}

    for _, assessment in records(db, "study_assessment_v1"):

        if assessment.get("classification") != "promising_followup":
            continue

        domain = assessment["domain"]

        if domain not in FIELDS:
            continue

        key = ":".join([
            domain,
            assessment["model"],
            assessment["horizon"]
        ])

        previous = selected.get(key)

        if previous is None or (
            assessment["gain_over_strongest_baseline"]
            > previous["gain_over_strongest_baseline"]
        ):
            selected[key] = assessment

    added = 0

    for key, assessment in selected.items():

        if exists(db, PLAN, key):
            continue

        row = db.execute("""
            SELECT payload FROM evidence
            WHERE kind='completed_study'
              AND identity=? AND sha256=?
        """, (
            assessment["source_identity"],
            assessment["source_sha256"]
        )).fetchone()

        if row is None:
            raise ValueError("Original study missing")

        if memory.digest(row[0]) != assessment["source_sha256"]:
            raise ValueError("Original study checksum mismatch")

        archived = json.loads(row[0])
        spec = reasoning.unpack(archived["spec"])
        result = reasoning.unpack(archived["result"])

        candidate = assessment["best_candidate"]
        definition = spec["model"]["families"][candidate]

        horizon = assessment["horizon"]

        if horizon.startswith("h"):
            minutes = int(horizon[1:]) * 60
        elif horizon.startswith("m"):
            minutes = int(horizon[1:])
        else:
            continue

        indices = definition["indices"]
        weights = result["solutions"][candidate]

        if len(indices) != len(weights):
            raise ValueError("Invalid candidate parameters")

        if not all(math.isfinite(w) for w in weights):
            raise ValueError("Nonfinite candidate parameters")

        start = time.time()

        plan = {
            "policy": POLICY,
            "domain": assessment["domain"],
            "model": assessment["model"],
            "horizon_minutes": minutes,
            "field": FIELDS[assessment["domain"]],
            "candidate": candidate,
            "indices": indices,
            "weights": weights,
            "source_identity": assessment["source_identity"],
            "source_sha256": assessment["source_sha256"],
            "start": start,
            "end": start + 14 * DAY,
            "final_after": start + 15 * DAY + minutes * 60,
            "hypothesis":
                "Frozen residual correction improves future forecasts",
            "production_eligible": False
        }

        added += memory.store(db, PLAN, key, plan)

    db.commit()
    return added

def features(row):
    initial = row["initial"]
    forecast = row["forecast"]
    ambient = row["ambient"]

    delta = None if ambient is None else (initial - ambient) / 10

    plugged = None if row["plugged_in"] is None else float(
        bool(row["plugged_in"])
    )

    charging = None if row["charging_state"] is None else float(
        str(row["charging_state"]).lower() == "charging"
    )

    driving = None if (
        row["shift_state"] is None and row["state"] is None
    ) else float(
        row["shift_state"] in ("D", "R")
        or str(row["state"]).lower() == "driving"
    )

    climate, precondition, heater = (
        None if row[k] is None else float(bool(row[k]))
        for k in (
            "climate_on",
            "preconditioning",
            "battery_heater_on"
        )
    )

    return [
        1.0,
        (initial - 20) / 10,
        (forecast - initial) / 10,
        None if ambient is None else ambient / 20,
        delta,
        plugged,
        charging,
        driving,
        climate,
        precondition,
        heater,
        None if delta is None else max(0, delta),
        None if delta is None else min(0, delta),
        None if None in (charging, ambient)
            else charging * ambient / 20,
        None if None in (driving, ambient)
            else driving * ambient / 20,
        None if None in (climate, delta)
            else climate * delta
    ]

def predict(plan, row):
    x = features(row)
    values = [x[i] for i in plan["indices"]]

    if any(v is None or not math.isfinite(v) for v in values):
        return None

    prediction = row["forecast"] + math.fsum(
        v * w for v, w in zip(
            values, plan["weights"], strict=True
        )
    )

    return prediction if math.isfinite(prediction) else None

def capture(db, source, key, plan):
    now = time.time()

    if now >= plan["end"]:
        return 0

    field = plan["field"]

    if field not in FIELDS.values():
        raise ValueError("Invalid target field")

    rows = source.execute(f"""
        SELECT a.id,a.generation,
               a.predicted_at AS issued,
               a.target_ts AS target,
               a.predicted_value AS forecast,
               a.source_telemetry_id,
               s.car_id,
               s.{field} AS initial,
               s.outside_temp_c AS ambient,
               s.plugged_in,s.state,s.shift_state,
               s.charging_state,s.climate_on,
               s.preconditioning,s.battery_heater_on
        FROM prediction_audit a
        JOIN telemetry s ON s.id=a.source_telemetry_id
        WHERE a.model_name=?
          AND a.target_field=?
          AND a.horizon_minutes=?
          AND a.predicted_at>=?
          AND a.predicted_at<=?
          AND a.target_ts>?
          AND a.actual_telemetry_id IS NULL
          AND s.source='tessie_api'
          AND abs(s.ts-a.predicted_at)<=1
          AND abs(a.target_ts-a.predicted_at-60*a.horizon_minutes)<=1
        ORDER BY a.predicted_at DESC
        LIMIT 256
    """, (
        plan["model"],
        field,
        plan["horizon_minutes"],
        max(plan["start"], now - 3600),
        now,
        now + 300
    )).fetchall()

    added = 0

    for row in rows:
        identity = key + ":" + str(row["id"])

        if exists(db, FORECAST, identity):
            continue

        if any(
            row[k] is None or not math.isfinite(row[k])
            for k in ("initial", "forecast")
        ):
            continue

        predicted = predict(plan, row)

        if predicted is None:
            continue

        captured = time.time()

        if captured + 300 >= row["target"]:
            continue

        forecast = {
            "plan": key,
            "audit_id": row["id"],
            "generation": row["generation"],
            "source_telemetry_id": row["source_telemetry_id"],
            "car_id": row["car_id"],
            "issued": row["issued"],
            "target": row["target"],
            "captured": captured,
            "production": row["forecast"],
            "persistence": row["initial"],
            "candidate": predicted,
            "features": features(row),
            "production_eligible": False
        }

        added += memory.store(
            db, FORECAST, identity, forecast
        )

    db.commit()
    return added

def resolve(db, source, plans):
    now = time.time()
    added = 0

    pending = db.execute("""
        SELECT f.identity,f.sha256,f.payload
        FROM evidence f
        WHERE f.kind=?
          AND json_extract(
              CAST(f.payload AS TEXT),'$.target'
          )<=?
          AND NOT EXISTS (
              SELECT 1 FROM evidence o
              WHERE o.kind=? AND o.identity=f.identity
          )
        ORDER BY f.created_at
        LIMIT 256
    """, (FORECAST, now, OUTCOME)).fetchall()

    for identity, checksum, payload in pending:

        if memory.digest(payload) != checksum:
            raise ValueError("Forecast integrity failure")

        forecast = json.loads(payload)
        plan = plans[forecast["plan"]]
        field = plan["field"]

        if field not in FIELDS.values():
            raise ValueError("Invalid target field")

        actual = source.execute(f"""
            SELECT t.{field} AS actual,
                   t.ts AS measured,
                   t.id AS actual_id
            FROM prediction_audit a
            JOIN telemetry t ON t.id=a.actual_telemetry_id
            WHERE a.id=?
              AND a.status='resolved'
              AND a.source_telemetry_id=?
              AND a.model_name=?
              AND a.target_field=?
              AND a.generation IS ?
              AND a.predicted_at=?
              AND a.target_ts=?
              AND a.predicted_value=?
              AND a.resolution_gap_seconds<=300
              AND t.source='tessie_api'
              AND t.car_id=?
              AND t.ts>?
              AND t.ts<=?
              AND abs(t.ts-a.target_ts)<=300
        """, (
            forecast["audit_id"],
            forecast["source_telemetry_id"],
            plan["model"],
            field,
            forecast["generation"],
            forecast["issued"],
            forecast["target"],
            forecast["production"],
            forecast["car_id"],
            forecast["captured"],
            now
        )).fetchone()

        outcome = {
            "plan": forecast["plan"],
            "forecast_sha256": checksum
        }

        if actual is not None and (
            actual["actual"] is not None
            and math.isfinite(actual["actual"])
            and -60 <= actual["actual"] <= 120
        ):
            outcome.update({
                "status": "resolved",
                "actual": actual["actual"],
                "measured": actual["measured"],
                "actual_id": actual["actual_id"],
                "utc_day": int(forecast["issued"] // DAY)
            })

        elif now > forecast["target"] + DAY:
            outcome["status"] = "expired_without_qualified_outcome"

        else:
            continue

        added += memory.store(
            db, OUTCOME, identity, outcome
        )

    db.commit()
    return added

def report(db, plans):
    now = time.time()
    summary = []

    for key, plan in plans.items():

        counts = defaultdict(int)
        rows = []
        candidates = []

        for checksum, payload, outcome_checksum, outcome_payload in db.execute("""
            SELECT f.sha256,f.payload,o.sha256,o.payload
            FROM evidence f
            LEFT JOIN evidence o
              ON o.kind=? AND o.identity=f.identity
            WHERE f.kind=?
              AND json_extract(
                  CAST(f.payload AS TEXT),'$.plan'
              )=?
        """, (OUTCOME, FORECAST, key)):

            counts["captured"] += 1

            if memory.digest(payload) != checksum:
                raise ValueError("Forecast hash mismatch")

            if outcome_payload is None:
                counts["pending"] += 1
                continue

            if memory.digest(outcome_payload) != outcome_checksum:
                raise ValueError("Outcome hash mismatch")

            f = json.loads(payload)
            o = json.loads(outcome_payload)

            if o["forecast_sha256"] != checksum:
                raise ValueError("Outcome provenance mismatch")

            counts[o["status"]] += 1

            if o["status"] != "resolved":
                continue

            rows.append([
                None,
                f["production"],
                o["actual"],
                o["utc_day"],
                f["persistence"]
            ])

            candidates.append(f["candidate"])

        item = {
            "plan": key,
            "candidate": plan["candidate"],
            "counts": dict(counts),
            "start": plan["start"],
            "end": plan["end"],
            "production_eligible": False,
            "status": (
                "collection_closed"
                if now >= plan["final_after"]
                and counts["pending"] == 0
                else "collecting"
            )
        }

        if rows:
            baseline = reasoning.score(
                rows, [r[1] for r in rows]
            )

            persistence = reasoning.score(
                rows, [r[4] for r in rows]
            )

            candidate = reasoning.score(rows, candidates)

            item.update({
                "production": baseline,
                "persistence": persistence,
                "candidate_score": candidate,
                "gain_celsius":
                    baseline["day_balanced_mae"]
                    - candidate["day_balanced_mae"],
                "gain_over_strongest_baseline":
                    min(
                        baseline["day_balanced_mae"],
                        persistence["day_balanced_mae"]
                    ) - candidate["day_balanced_mae"],
                "minimum_evidence_met":
                    len(rows) >= 50
                    and candidate["utc_days"] >= 7
            })

        summary.append(item)

    result = {
        "policy": POLICY,
        "updated": now,
        "experiments": summary,
        "automatic_production_promotion": False
    }

    temporary = REPORT.with_suffix(".tmp")
    temporary.write_text(
        json.dumps(result, indent=2, allow_nan=False)
    )
    temporary.chmod(0o600)
    os.replace(temporary, REPORT)

    for item in summary:
        print(
            item["plan"],
            "|", item["candidate"],
            "|", item["status"],
            "|", item["counts"]
        )

    print("Active experiment records:", len(summary))
    print("Report:", REPORT)

def selftest():
    row = {
        "initial": 30,
        "forecast": 28,
        "ambient": 10,
        "plugged_in": 1,
        "charging_state": "charging",
        "state": "parked",
        "shift_state": "P",
        "climate_on": 0,
        "preconditioning": 0,
        "battery_heater_on": 0
    }

    x = features(row)

    assert len(x) == 16
    assert x[1] == 1
    assert x[4] == 2

    plan = {
        "indices": [0, 1],
        "weights": [0.5, 0.25]
    }

    assert predict(plan, row) == 28.75

    row["ambient"] = None

    assert predict(
        {"indices": [4], "weights": [1]},
        row
    ) is None

    print("Feature calculation: PASS")
    print("Frozen candidate inference: PASS")
    print("Missing feature rejection: PASS")

def main():
    with memory.connect() as db:

        added = plan_experiments(db)
        plans = dict(records(db, PLAN))

        print("New frozen experiments:", added)

        source = sqlite3.connect(
            SOURCE.resolve().as_uri() + "?mode=ro",
            uri=True, timeout=5
        )

        try:
            source.row_factory = sqlite3.Row
            source.execute("PRAGMA query_only=ON")

            captured = sum(
                capture(db, source, key, plan)
                for key, plan in plans.items()
            )

            resolved = resolve(db, source, plans)

        finally:
            source.close()

        print("New shadow forecasts:", captured)
        print("New outcome records:", resolved)

        report(db, plans)

if __name__ == "__main__":
    if "--selftest" in sys.argv:
        selftest()
    else:
        main()
