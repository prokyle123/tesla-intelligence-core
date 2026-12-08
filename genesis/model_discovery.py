import json
import math
import statistics
import time
import os
import sys
import sqlite3
from pathlib import Path

import scientific_memory as memory
import scientific_reasoning as reasoning

ROOT = Path.home() / ".local/share/ghost-genesis"
POLICY = "genesis-robust-discovery-v1"
KIND = "model_discovery_v1"
REPORT = ROOT / "model-discovery.json"

def dot(a, b):
    return math.fsum(
        x*y for x,y in zip(a,b,strict=True)
    )

def fit(x, y, ridge, weights):
    n = len(x)
    p = len(x[0])

    if n < 5 or not 0 < ridge <= 2:
        raise ValueError("Invalid training configuration")

    columns = list(zip(*x))
    weighted = [
        [v*w for v,w in zip(c,weights)]
        for c in columns
    ]

    matrix = [[0.0]*p for _ in range(p)]
    right = [
        dot(weighted[i], y)/n for i in range(p)
    ]

    for i in range(p):
        for j in range(i+1):
            matrix[i][j] = (
                dot(weighted[i],columns[j])/n
                + (ridge if i==j else 0.0)
            )

    lower = [[0.0]*p for _ in range(p)]

    for i in range(p):
        for j in range(i+1):
            value = matrix[i][j] - math.fsum(
                lower[i][k]*lower[j][k]
                for k in range(j)
            )

            lower[i][j] = (
                math.sqrt(value) if i==j
                else value/lower[j][j]
            )

    solution = [0.0]*p

    for i in range(p):
        solution[i] = (
            right[i] - math.fsum(
                lower[i][j]*solution[j]
                for j in range(i)
            )
        )/lower[i][i]

    for i in reversed(range(p)):
        solution[i] = (
            solution[i] - math.fsum(
                lower[j][i]*solution[j]
                for j in range(i+1,p)
            )
        )/lower[i][i]

    if not all(map(math.isfinite,solution)):
        raise ValueError("Nonfinite fitted parameters")

    return solution

def robust_fit(x,y,ridge,initial):
    current = list(initial)

    errors = [
        target-dot(row,current)
        for row,target in zip(x,y)
    ]

    center = statistics.median(errors)

    mad = statistics.median(
        abs(e-center) for e in errors
    )

    scale = max(0.1,1.4826*mad)
    delta = 1.345*scale

    converged = False

    for iteration in range(20):

        errors = [
            target-dot(row,current)
            for row,target in zip(x,y)
        ]

        weights = [
            min(1.0,delta/max(abs(e),1e-12))
            for e in errors
        ]

        updated = fit(x,y,ridge,weights)

        change = max(
            abs(a-b) for a,b in zip(current,updated)
        )

        current = updated

        if change < 1e-8:
            converged = True
            break

    return current, {
        "iterations": iteration+1,
        "huber_delta": delta,
        "converged": converged
    }

def evaluate(rows, indices, weights):
    predictions = [
        r[1] + dot(
            [r[0][i] for i in indices],
            weights
        )
        for r in rows
    ]

    return reasoning.score(rows,predictions)

def investigate(record, assessment):
    started = time.monotonic_ns()

    spec = reasoning.unpack(record["spec"])
    result = reasoning.unpack(record["result"])
    evaluation = reasoning.unpack(record["calibration"])

    family = assessment["best_candidate"]
    definition = spec["model"]["families"][family]

    indices = definition["indices"]
    ridge = float(definition["ridge"])

    training = spec["rows"]

    x = [
        [float(r[i]) for i in indices]
        for r in training
    ]

    y = [float(r[-1]) for r in training]

    if not all(
        math.isfinite(v)
        for row in x for v in row
    ) or not all(map(math.isfinite,y)):
        raise ValueError("Nonfinite training data")

    original = result["solutions"][family]

    reconstructed = fit(
        x,y,ridge,[1.0]*len(y)
    )

    maximum_gap = max(
        abs(a-b)
        for a,b in zip(
            original,reconstructed,strict=True
        )
    )

    if maximum_gap > 0.000001:
        raise ValueError(
            "Original ridge coefficient parity failed"
        )

    baseline = evaluate(
        evaluation,indices,original
    )

    reasoning.check_score(
        baseline,
        assessment["candidates"][family]
    )

    robust, details = robust_fit(
        x,y,ridge,reconstructed
    )

    measured = evaluate(
        evaluation,indices,robust
    )

    gain = (
        baseline["day_balanced_mae"]
        - measured["day_balanced_mae"]
    )

    production = assessment["production"]
    persistence = assessment["persistence"]

    strongest = min(
        production["day_balanced_mae"],
        persistence["day_balanced_mae"],
        baseline["day_balanced_mae"]
    )

    strongest_gain = (
        strongest-measured["day_balanced_mae"]
    )

    wins = sum(
        measured["daily_mae"][day] < error
        for day,error in baseline["daily_mae"].items()
    )

    days = measured["utc_days"]

    if not details["converged"]:
        classification = "optimization_not_converged"

    elif (
        days >= 3
        and strongest_gain >= .03
        and wins/days >= 2/3
    ):
        classification = "promising_robust_candidate"

    elif gain > 0:
        classification = "limited_robust_improvement"

    else:
        classification = "no_robust_improvement"

    return {
        "policy": POLICY,
        "classification": classification,
        "domain": assessment["domain"],
        "model": assessment["model"],
        "horizon": assessment["horizon"],
        "units": assessment["units"],
        "family": family,
        "indices": indices,
        "ridge": ridge,
        "robust_weights": robust,
        "original_weights": original,
        "ridge_coefficient_disagreement": maximum_gap,
        "training_windows": len(training),
        "original_score": baseline,
        "robust_score": measured,
        "gain_over_ridge": gain,
        "gain_over_strongest_baseline": strongest_gain,
        "improved_days": wins,
        "evaluation_days": days,
        "optimization": details,
        "compute_ns": time.monotonic_ns()-started,
        "backend": "Pi ARM CPU",
        "evaluation_type": "reused_development_cohort",
        "independent_prospective_validation": False,
        "production_eligible": False
    }

def selftest():
    x = [[1.0] for _ in range(20)]
    y = [2.0]*19+[100.0]

    ordinary = fit(x,y,.05,[1.0]*len(y))

    robust,details = robust_fit(
        x,y,.05,ordinary
    )

    assert abs(robust[0]-2.0) < abs(ordinary[0]-2.0)
    assert details["converged"]

    clean = fit(
        x,[2.0]*20,.05,[1.0]*20
    )

    assert abs(clean[0]-2.0/1.05)<1e-10

    print("Ridge reconstruction: PASS")
    print("Robust outlier resistance: PASS")

def run():
    with memory.connect() as db:

        assessments = db.execute("""
            SELECT sha256,payload
            FROM evidence
            WHERE kind='study_assessment_v1'
            ORDER BY created_at
        """).fetchall()

        added = 0

        for checksum,payload in assessments:

            if memory.digest(payload)!=checksum:
                raise ValueError("Assessment hash mismatch")

            a = json.loads(payload)

            if a.get("domain") not in (
                "battery_thermal","cabin_thermal"
            ):
                continue

            if not a.get("independent_score_recalculation"):
                continue

            identity = a["source_sha256"]+":"+checksum

            if db.execute("""
                SELECT 1 FROM evidence
                WHERE kind=? AND identity=?
            """,(KIND,identity)).fetchone():
                continue

            source = db.execute("""
                SELECT payload FROM evidence
                WHERE kind='completed_study'
                  AND identity=? AND sha256=?
            """,(
                a["source_identity"],
                a["source_sha256"]
            )).fetchone()

            if not source:
                raise ValueError("Missing original study")

            if memory.digest(source[0])!=a["source_sha256"]:
                raise ValueError("Study checksum mismatch")

            try:
                finding = investigate(
                    json.loads(source[0]),a
                )

            except (ValueError,KeyError,TypeError,ArithmeticError) as error:
                finding = {
                    "classification": "verification_blocked",
                    "reason": str(error),
                    "model": a["model"],
                    "production_eligible": False
                }

            finding["source_identity"] = a["source_identity"]
            finding["source_sha256"] = a["source_sha256"]
            finding["assessment_sha256"] = checksum

            added += memory.store(
                db,KIND,identity,finding
            )

            db.commit()

            if added>=8:
                break

        findings = []

        for checksum,payload in db.execute("""
            SELECT sha256,payload FROM evidence
            WHERE kind=?
        """,(KIND,)):

            if memory.digest(payload)!=checksum:
                raise ValueError("Discovery hash mismatch")

            findings.append(json.loads(payload))

        report = {
            "policy": POLICY,
            "updated_at": time.time(),
            "new_investigations": added,
            "total_investigations": len(findings),
            "findings": findings,
            "automatic_production_promotion": False
        }

        temporary = REPORT.with_suffix(".tmp")
        temporary.write_text(
            json.dumps(report,indent=2,allow_nan=False)
        )
        temporary.chmod(0o600)
        os.replace(temporary,REPORT)

        print("\n===== GENESIS MATHEMATICAL DISCOVERIES =====")
        print("New investigations:",added)
        print("Total investigations:",len(findings))

        for f in findings:
            if "gain_over_ridge" in f:
                print(
                    f["model"],
                    "|",f["family"],
                    "| gain:",round(f["gain_over_ridge"],6),
                    "| strongest gain:",
                    round(f["gain_over_strongest_baseline"],6),
                    "| days:",f["evaluation_days"],
                    "|",f["classification"]
                )
            else:
                print(
                    f["model"],
                    "|",f["classification"],
                    "|",f.get("reason","")
                )

        print("Report:",REPORT)
        print("Production promotion: DISABLED")

if __name__=="__main__":
    if "--selftest" in sys.argv:
        selftest()
    else:
        run()
