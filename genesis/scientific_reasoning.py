import base64
import hashlib
import json
import math
import os
import statistics
import time
from collections import Counter, defaultdict
from pathlib import Path

import scientific_memory as memory

ROOT = Path.home() / ".local/share/ghost-genesis"
REPORT = ROOT / "research-intelligence.json"
POLICY = "genesis-reasoning-v1"

def unpack(value):
    if isinstance(value, dict):
        if value.get("__sqlite_type__") != "BLOB":
            return value
        raw = base64.b64decode(value["data"], validate=True)
        if len(raw) != value["length"]:
            raise ValueError("Archived BLOB length mismatch")
        if hashlib.sha256(raw).hexdigest() != value["sha256"]:
            raise ValueError("Archived BLOB checksum mismatch")
        return json.loads(raw)
    return json.loads(value)

def score(rows, predictions):
    days = defaultdict(list)
    errors = []

    for row, prediction in zip(rows, predictions, strict=True):
        error = float(row[2]) - float(prediction)

        if not math.isfinite(error):
            raise ValueError("Nonfinite prediction error")

        errors.append(error)
        days[row[3]].append(abs(error))

    if not errors:
        raise ValueError("Empty evaluation set")

    daily = {
        str(day): statistics.mean(values)
        for day, values in days.items()
    }

    return {
        "mae": statistics.mean(map(abs, errors)),
        "bias": statistics.mean(errors),
        "day_balanced_mae": statistics.mean(daily.values()),
        "windows": len(errors),
        "utc_days": len(days),
        "daily_mae": daily
    }

def check_score(computed, reported):
    for key in (
        "mae", "bias", "day_balanced_mae",
        "windows", "utc_days"
    ):
        if not math.isclose(
            computed[key], reported[key],
            rel_tol=1e-8, abs_tol=1e-8
        ):
            raise ValueError("Reported score mismatch: " + key)

def assess(record):
    spec = unpack(record["spec"])
    receipt = unpack(record["receipt"])
    result = unpack(record["result"])
    rows = unpack(record["calibration"])
    model = spec["model"]

    if receipt.get("validation") != "PI_INTELLIGENCE_CERTIFIED":
        return {
            "classification": "unsupported_certificate",
            "production_eligible": False
        }

    production = score(rows, [r[1] for r in rows])
    persistence = score(rows, [r[4] for r in rows])

    baseline_name = (
        "zero_consumption"
        if spec["horizon"] == "trip"
        else "persistence"
    )

    check_score(
        production,
        receipt["development_baselines"]["production"]
    )

    check_score(
        persistence,
        receipt["development_baselines"][baseline_name]
    )

    candidates = {}

    for name, definition in model["families"].items():
        indices = definition["indices"]
        weights = result["solutions"][name]

        predictions = [
            row[1] + math.fsum(
                row[0][i] * w
                for i, w in zip(indices, weights, strict=True)
            )
            for row in rows
        ]

        measured = score(rows, predictions)

        check_score(
            measured,
            receipt["development_candidates"][name]
        )

        candidates[name] = measured

    best_name = min(
        candidates,
        key=lambda name: candidates[name]["day_balanced_mae"]
    )

    best = candidates[best_name]

    strongest = min(
        production["day_balanced_mae"],
        persistence["day_balanced_mae"]
    )

    gain = production["day_balanced_mae"] - best["day_balanced_mae"]
    baseline_gain = strongest - best["day_balanced_mae"]

    daily_wins = sum(
        best["daily_mae"][day] < baseline
        for day, baseline in production["daily_mae"].items()
    )

    days = best["utc_days"]
    win_fraction = daily_wins / days

    threshold = (
        0.02 if model["units"] == "percentage points"
        else 0.03
    )

    if days < 3:
        classification = "needs_more_evaluation_days"
    elif baseline_gain >= threshold and win_fraction >= 2/3:
        classification = "promising_followup"
    elif gain > 0:
        classification = "limited_improvement"
    else:
        classification = "no_demonstrated_improvement"

    return {
        "policy": POLICY,
        "domain": model["domain"],
        "model": model["source_model"],
        "horizon": spec["horizon"],
        "units": model["units"],
        "question": model.get("question"),
        "classification": classification,
        "independent_score_recalculation": True,
        "production": production,
        "persistence": persistence,
        "candidates": candidates,
        "best_candidate": best_name,
        "absolute_gain": gain,
        "gain_over_strongest_baseline": baseline_gain,
        "improved_days": daily_wins,
        "evaluation_days": days,
        "daily_win_fraction": win_fraction,
        "next_question": (
            "Does the best candidate retain its improvement "
            "on a new independent chronological cohort?"
            if classification == "promising_followup"
            else "Is improvement supported by additional "
                 "independent observations or new predictors?"
        ),
        "production_eligible": False
    }

def selftest():
    rows = [
        [[1.0], 10.0, 12.0, day, 9.0]
        for day in (1, 2, 3)
    ]

    reference = score(rows, [12.0] * 3)
    assert reference["mae"] == 0
    assert reference["utc_days"] == 3

    baseline = score(rows, [10.0] * 3)
    assert baseline["mae"] == 2

    check_score(baseline, dict(baseline))

    bad = dict(baseline, mae=999)

    try:
        check_score(baseline, bad)
    except ValueError:
        pass
    else:
        raise AssertionError("Invalid score was accepted")

    sample = {"test": [1, 2, 3]}
    raw = json.dumps(sample).encode()

    assert unpack(memory.encode_binary(raw)) == sample

    print("Score calculation: PASS")
    print("Daily evaluation: PASS")
    print("Incorrect score rejection: PASS")
    print("Archived binary recovery: PASS")

def run():
    with memory.connect() as db:

        records = db.execute("""
            SELECT identity, sha256, payload
            FROM evidence e
            WHERE kind='completed_study'
            AND NOT EXISTS (
                SELECT 1 FROM evidence a
                WHERE a.kind='study_assessment_v1'
                AND a.identity=e.identity || ':' || e.sha256
            )
            ORDER BY created_at
            LIMIT 32
        """).fetchall()

        for identity, checksum, payload in records:

            if memory.digest(payload) != checksum:
                raise ValueError("Scientific archive checksum mismatch")

            try:
                assessment = assess(json.loads(payload))
            except (ValueError, KeyError, TypeError) as error:
                assessment = {
                    "classification": "verification_blocked",
                    "reason": str(error),
                    "production_eligible": False
                }

            assessment["source_identity"] = identity
            assessment["source_sha256"] = checksum

            memory.store(
                db,
                "study_assessment_v1",
                identity + ":" + checksum,
                assessment
            )

        db.commit()

        assessments = [
            json.loads(payload)
            for payload, in db.execute("""
                SELECT payload FROM evidence
                WHERE kind='study_assessment_v1'
            """)
        ]

        counts = Counter(
            a["classification"] for a in assessments
        )

        promising = sorted(
            [
                a for a in assessments
                if a["classification"] == "promising_followup"
            ],
            key=lambda a: a["gain_over_strongest_baseline"],
            reverse=True
        )

        report = {
            "policy": POLICY,
            "updated_at": time.time(),
            "studies_assessed": len(assessments),
            "classifications": dict(counts),
            "promising_investigations": promising,
            "assessments": assessments,
            "automatic_production_promotion": False
        }

        temporary = REPORT.with_suffix(".tmp")
        temporary.write_text(
            json.dumps(report, indent=2, allow_nan=False)
        )
        temporary.chmod(0o600)
        os.replace(temporary, REPORT)

        print("\n===== GENESIS RESEARCH INTELLIGENCE =====")
        print("New assessments:", len(records))
        print("Total studies assessed:", len(assessments))

        for name, count in sorted(counts.items()):
            print(name + ":", count)

        print("\n===== SCIENTIFIC FINDINGS =====")

        for a in assessments:
            if "best_candidate" not in a:
                print(
                    a["source_identity"][:12],
                    a["classification"],
                    a.get("reason", "")
                )
                continue

            print(
                a["domain"],
                a["model"],
                a["horizon"],
                "| best:", a["best_candidate"],
                "| gain:", round(a["absolute_gain"], 6),
                a["units"],
                "| days:", a["evaluation_days"],
                "|", a["classification"]
            )

        print("\nReport:", REPORT)
        print("Production promotion: DISABLED")

if __name__ == "__main__":
    import sys

    if "--selftest" in sys.argv:
        selftest()
    else:
        run()
