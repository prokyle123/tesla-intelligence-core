import copy
import json
import math
import os
import sqlite3
import time
from collections import Counter
from pathlib import Path

import scientific_memory as memory
import scientific_reasoning as reasoning
import model_discovery as discovery

ROOT = Path.home() / ".local/share/ghost-genesis"
REPORT = ROOT / "research-validation.json"

SOURCE = Path(
    "/var/lib/ghost-research-lab-pi/edge.sqlite3"
)

POLICY = "genesis-validation-v1"

def records(db, kind):
    output = {}

    for identity, checksum, payload in db.execute(
        "SELECT identity,sha256,payload FROM evidence WHERE kind=?",
        (kind,)
    ):
        if memory.digest(payload) != checksum:
            raise ValueError("Evidence integrity failure")

        if identity in output:
            raise ValueError("Ambiguous evidence identity")

        output[identity] = (
            checksum, json.loads(payload)
        )

    return output

def normalize(spec):
    spec = copy.deepcopy(spec)
    spec["model"].pop("worker_class", None)
    spec["model"].pop("reassigned_at", None)
    return spec

def verify_campaign(queue, plan):
    identity = plan["identity"]

    row = queue.execute("""
        SELECT j.state,j.receipt,j.result,
               s.spec,s.calibration
        FROM jobs j
        JOIN edge_studies s ON s.id=j.id
        WHERE j.id=?
    """, (identity,)).fetchone()

    result = {
        "identity": identity,
        "model": plan["model"],
        "preferred_worker": plan["preferred_worker"],
        "production_eligible": False
    }

    if row is None:
        return dict(result, state="missing")

    result["state"] = row["state"]

    if row["state"] != "finished":
        return result

    spec = reasoning.unpack(row["spec"])
    receipt = reasoning.unpack(row["receipt"])
    returned = reasoning.unpack(row["result"])
    evaluation = reasoning.unpack(row["calibration"])

    if normalize(spec) != normalize(plan["assignment"]):
        raise ValueError("Frozen assignment changed")

    if evaluation != plan["private_evaluation"]:
        raise ValueError("Private evaluation changed")

    if receipt.get("validation") != "PI_INTELLIGENCE_CERTIFIED":
        raise ValueError("Missing Pi certificate")

    solutions = returned["solutions"]
    families = spec["model"]["families"]

    if set(solutions) != set(families):
        raise ValueError("Returned model family mismatch")

    scores = {}
    maximum_gap = 0.0

    for name, definition in families.items():
        indices = definition["indices"]
        ridge = definition["ridge"]

        x = [
            [r[i] for i in indices]
            for r in spec["rows"]
        ]

        y = [r[-1] for r in spec["rows"]]

        expected = discovery.fit(
            x, y, ridge, [1.0] * len(y)
        )

        weights = solutions[name]

        if not all(map(math.isfinite, weights)):
            raise ValueError("Nonfinite returned weights")

        gap = max(
            abs(a-b)
            for a,b in zip(
                expected,weights,strict=True
            )
        )

        if gap > .000001:
            raise ValueError("Independent coefficient check failed")

        maximum_gap = max(maximum_gap, gap)

        score = discovery.evaluate(
            evaluation,indices,weights
        )

        reasoning.check_score(
            score,
            receipt["development_candidates"][name]
        )

        scores[name] = score

    reference = scores["reference"]

    production = reasoning.score(
        evaluation,[r[1] for r in evaluation]
    )

    persistence = reasoning.score(
        evaluation,[r[4] for r in evaluation]
    )

    best = min(
        scores,
        key=lambda name: scores[name]["day_balanced_mae"]
    )

    gain = (
        reference["day_balanced_mae"]
        - scores[best]["day_balanced_mae"]
    )

    strongest = min(
        reference["day_balanced_mae"],
        production["day_balanced_mae"],
        persistence["day_balanced_mae"]
    )

    strongest_gain = (
        strongest-scores[best]["day_balanced_mae"]
    )

    result.update({
        "state": "verified",
        "reported_backend": receipt.get("backend"),
        "assigned_worker_class":
            spec["model"].get("worker_class"),
        "candidate_families": len(scores),
        "maximum_coefficient_disagreement": maximum_gap,
        "best_candidate": best,
        "gain_over_reference": gain,
        "gain_over_strongest_baseline": strongest_gain,
        "scores": scores,
        "production": production,
        "persistence": persistence,
        "solutions": solutions,
        "units": spec["model"]["units"],
        "evaluation_type": "reused_development_cohort",
        "independent_prospective_validation": False,
        "receipt": receipt
    })

    return result

def nonoverlapping(forecasts):
    selected = []
    end = float("-inf")

    for identity, checksum, forecast in sorted(
        forecasts,
        key=lambda row: (
            row[2]["target"],
            row[2]["issued"],
            row[0]
        )
    ):
        if not (
            forecast["issued"]
            <= forecast["captured"]
            < forecast["target"]-300
        ):
            continue

        if forecast["issued"] >= end:
            selected.append(
                (identity,checksum,forecast)
            )

            end = forecast["target"]+300

    return selected

def prospective(db):
    plans = records(db,"prospective_plan_v1")
    forecasts = records(db,"prospective_forecast_v1")
    outcomes = records(db,"prospective_outcome_v1")

    output = []

    for key, (_,plan) in plans.items():
        group = [
            (identity,checksum,f)
            for identity,(checksum,f)
            in forecasts.items()
            if f["plan"] == key
        ]

        selected = nonoverlapping(group)

        counts = Counter()
        rows = []
        predictions = []

        for identity,checksum,f in selected:
            if identity not in outcomes:
                counts["pending"] += 1
                continue

            _, outcome = outcomes[identity]

            if outcome["forecast_sha256"] != checksum:
                raise ValueError("Outcome provenance mismatch")

            counts[outcome["status"]] += 1

            if outcome["status"] != "resolved":
                continue

            rows.append([
                None,
                f["production"],
                outcome["actual"],
                outcome["utc_day"],
                f["persistence"]
            ])

            predictions.append(f["candidate"])

        item = {
            "experiment": key,
            "captured": len(group),
            "nonoverlapping": len(selected),
            "resolved_nonoverlapping": len(rows),
            "counts": dict(counts),
            "minimum_evidence_met": False,
            "production_eligible": False
        }

        if rows:
            baseline = reasoning.score(
                rows,[r[1] for r in rows]
            )

            persistence = reasoning.score(
                rows,[r[4] for r in rows]
            )

            candidate = reasoning.score(
                rows,predictions
            )

            item.update({
                "production": baseline,
                "persistence": persistence,
                "candidate": candidate,
                "gain_celsius":
                    baseline["day_balanced_mae"]
                    - candidate["day_balanced_mae"],
                "minimum_evidence_met":
                    len(rows)>=50
                    and candidate["utc_days"]>=7
            })

        output.append(item)

    return output

def selftest():
    def sample(i,issued):
        return (
            str(i),
            str(i),
            {
                "issued": issued,
                "captured": issued+10,
                "target": issued+3600
            }
        )

    assert len(nonoverlapping([
        sample(1,0),
        sample(2,60),
        sample(3,120),
        sample(4,3900)
    ])) == 2

    print("Nonoverlapping evidence selection: PASS")

def main():
    selftest()

    with memory.connect() as archive:
        campaigns = records(
            archive,
            "distributed_campaign_plan_v1"
        )

        results = []

        with sqlite3.connect(
            SOURCE.resolve().as_uri()+"?mode=ro",
            uri=True,timeout=5
        ) as queue:
            queue.row_factory = sqlite3.Row
            queue.execute("PRAGMA query_only=ON")

            for identity,(checksum,plan) in campaigns.items():
                try:
                    result = verify_campaign(queue,plan)

                except (
                    ValueError,KeyError,
                    TypeError,ArithmeticError
                ) as error:
                    result = {
                        "identity": identity,
                        "model": plan["model"],
                        "state": "verification_blocked",
                        "reason": str(error),
                        "production_eligible": False
                    }

                result["campaign_sha256"] = checksum

                if result["state"] == "verified":
                    memory.store(
                        archive,
                        "distributed_result_v1",
                        identity,
                        result
                    )

                results.append(result)

        archive.commit()

        experiments = prospective(archive)

        report = {
            "policy": POLICY,
            "updated_at": time.time(),
            "distributed_campaigns": results,
            "prospective_experiments": experiments,
            "automatic_production_promotion": False
        }

        temporary = REPORT.with_suffix(".tmp")

        temporary.write_text(
            json.dumps(
                report,indent=2,allow_nan=False
            )
        )

        temporary.chmod(0o600)
        os.replace(temporary,REPORT)

        print("\n===== DISTRIBUTED SCIENTIFIC RESULTS =====")

        for result in results:
            print(
                result["model"],
                "|",result["state"],
                "| backend:",
                result.get("reported_backend"),
                "| best:",
                result.get("best_candidate"),
                "| gain:",
                result.get("gain_over_reference"),
                "|",
                result.get("reason","")
            )

        print("\n===== STRICT PROSPECTIVE EVIDENCE =====")

        for experiment in experiments:
            print(
                experiment["experiment"],
                "| captured:",experiment["captured"],
                "| nonoverlapping:",
                experiment["nonoverlapping"],
                "| resolved:",
                experiment["resolved_nonoverlapping"],
                "| evidence minimum met:",
                experiment["minimum_evidence_met"]
            )

        print("\nReport:",REPORT)
        print("Production promotion: DISABLED")

if __name__ == "__main__":
    main()
