import copy
import json
import math
import os
import sqlite3
import time
from pathlib import Path

import scientific_memory as memory
import scientific_reasoning as reasoning
import distributed_discovery as distributed
import research_validation as validation

ROOT = Path.home() / ".local/share/ghost-genesis"
REPORT = ROOT / "autonomous-campaigns.json"
POLICY = "genesis-autonomous-campaign-v1"

MAX_PENDING = 8
MAX_NEW = 2
MIN_NEW_DAYS = 2
TERMINAL_FAILURES = {'failed','cancelled','superseded'}
OUTBOX = """CREATE TABLE IF NOT EXISTS genesis_campaign_admissions(
    identity TEXT PRIMARY KEY, plan TEXT NOT NULL
)"""

def evaluation_days(rows):
    return {int(row[3]) for row in rows}

def fresh_days(previous, candidate):
    if not previous:
        return set()

    return {
        day for day in candidate
        if day > max(previous)
    }

def verified_records(db, kind):
    for checksum, payload in db.execute(
        "SELECT sha256,payload FROM evidence WHERE kind=?",
        (kind,)
    ):
        if memory.digest(payload) != checksum:
            raise ValueError("Scientific evidence checksum mismatch")

        yield checksum, json.loads(payload)

def available_workers(queue):
    now = time.time()
    available = set()

    for seen, raw in queue.execute(
        "SELECT seen,capabilities FROM workers"
    ):
        worker = json.loads(raw)

        if (
            0 <= now-seen <= 120
            and worker.get("tier",0) >= 1
        ):
            available.add(
                worker.get("intelligence_class")
            )

    return available


def reconcile_admissions(archive, queue):
    """Copy only admissions committed together with their EDGE assignments."""
    for identity, payload in queue.execute("SELECT identity,plan FROM genesis_campaign_admissions"):
        plan = json.loads(payload)
        if plan["identity"] != identity:
            raise ValueError("Invalid campaign admission identity")
        memory.store(archive, "distributed_campaign_plan_v1", identity, plan)
    archive.commit()

def build_plan(assessment, original, previous):
    spec = reasoning.unpack(original["spec"])
    evaluation = reasoning.unpack(original["calibration"])

    model = spec["model"]

    if model.get("protocol") != "intelligence-residual-v1":
        return None

    if model.get("campaign") not in (
        "intelligence-initial",
        "intelligence-followup"
    ):
        return None

    if len(model["columns"]) != 16:
        return None

    previous_days = set()

    for plan in previous:
        previous_days.update(
            evaluation_days(plan["private_evaluation"])
        )

    new_days = fresh_days(
        previous_days,
        evaluation_days(evaluation)
    )

    if len(new_days) < MIN_NEW_DAYS:
        return None

    original_family = model["families"][
        assessment["best_candidate"]
    ]

    families = distributed.build_families(
        original_family["indices"],
        original_family["ridge"]
    )

    if not 2 <= len(families) <= 12:
        return None

    training = spec["rows"]

    if not 5 <= len(training) <= 1024:
        return None

    for definition in families.values():
        indices = definition["indices"]

        if not (
            1 <= len(indices) <= 12
            and len(indices) == len(set(indices))
            and all(0 <= i < 16 for i in indices)
            and .05 <= definition["ridge"] <= 2
        ):
            return None

        if not all(
            len(row) == 17
            and math.isfinite(row[-1])
            and all(
                row[i] is not None
                and math.isfinite(row[i])
                for i in indices
            )
            for row in training
        ):
            return None

        if not all(
            row[0][i] is not None
            and math.isfinite(row[0][i])
            for row in evaluation
            for i in indices
        ):
            return None

    target = assessment["model"]

    worker = distributed.TARGETS[target]

    identity = memory.digest(memory.encode({
        "policy": POLICY,
        "model": target,
        "training": training,
        "evaluation": evaluation,
        "families": families
    }))

    assignment = copy.deepcopy(spec)
    assignment["dataset"] = identity

    assignment["model"].update({
        "campaign": POLICY,
        "families": families,
        "worker_class": worker,
        "tier": "A",
        "purpose": "exploratory",
        "parent": None,
        "question":
            "Do feature ablation findings persist "
            "on a newer chronological cohort?"
    })

    assignment["model"].pop("reassigned_at",None)

    return {
        "policy": POLICY,
        "identity": identity,
        "model": target,
        "source_identity": assessment["source_identity"],
        "source_sha256": assessment["source_sha256"],
        "preferred_worker": worker,
        "original_spec": spec,
        "assignment": assignment,
        "private_evaluation": evaluation,
        "new_evaluation_days": sorted(new_days),
        "evaluation_type": "newer_development_cohort",
        "production_eligible": False
    }

def selftest():
    assert fresh_days({1,2,3},{2,3,4,5}) == {4,5}
    assert fresh_days({1,2,3},{1,2,3}) == set()
    assert fresh_days({1,2,3},{1,2}) == set()

    print("Fresh chronological evidence gate: PASS")

def main():
    selftest()

    decisions = []
    admitted = 0

    with memory.connect() as archive:
        queue_path = distributed.SOURCE.resolve().as_uri()+"?mode=rw"
        with sqlite3.connect(queue_path,uri=True,timeout=10) as queue:
            queue.execute(OUTBOX)
            reconcile_admissions(archive,queue)

        previous = [
            plan for _,plan in verified_records(
                archive,"distributed_campaign_plan_v1"
            )
        ]

        verified = {
            result["identity"]
            for _,result in verified_records(
                archive,"distributed_result_v1"
            )
            if result["state"] == "verified"
        }

        assessments = [
            a for _,a in verified_records(
                archive,"study_assessment_v1"
            )
            if a.get("classification") == "promising_followup"
        ]

        with sqlite3.connect(
            queue_path,
            uri=True,timeout=10
        ) as queue:

            for model,worker in distributed.TARGETS.items():

                prior = [
                    p for p in previous
                    if p["model"] == model
                ]

                decision = {
                    "model": model,
                    "preferred_worker": worker,
                    "state": "waiting for fresh evidence"
                }

                if not prior:
                    decision["state"] = "pilot required"

                elif any(
                    p["identity"] not in verified and queue.execute(
                        "SELECT state FROM jobs WHERE id=?",(p["identity"],)
                    ).fetchone() not in {(state,) for state in TERMINAL_FAILURES}
                    for p in prior
                ):
                    decision["state"] = (
                        "awaiting previous campaign verification"
                    )

                elif admitted >= MAX_NEW:
                    decision["state"] = "admission limit reached"

                else:
                    candidates = []

                    for a in assessments:

                        if a["model"] != model:
                            continue

                        if a["gain_over_strongest_baseline"] < .03:
                            continue

                        source = archive.execute("""
                            SELECT payload FROM evidence
                            WHERE kind='completed_study'
                            AND identity=? AND sha256=?
                        """,(
                            a["source_identity"],
                            a["source_sha256"]
                        )).fetchone()

                        if source is None:
                            continue

                        if memory.digest(source[0]) != a["source_sha256"]:
                            raise ValueError("Source checksum mismatch")

                        plan = build_plan(
                            a,json.loads(source[0]),prior
                        )

                        if plan:
                            candidates.append(plan)

                    if candidates:

                        plan = max(
                            candidates,
                            key=lambda p: (
                                max(p["new_evaluation_days"]),
                                len(p["new_evaluation_days"])
                            )
                        )

                        queue.execute("BEGIN IMMEDIATE")

                        pending = queue.execute("""
                            SELECT count(*) FROM jobs
                            WHERE state IN ('queued','leased')
                        """).fetchone()[0]

                        if pending >= MAX_PENDING:
                            decision["state"] = "queue capacity reached"
                            queue.rollback()

                        else:
                            identity = plan["identity"]

                            exists = archive.execute("""
                                SELECT 1 FROM evidence
                                WHERE kind='distributed_campaign_plan_v1'
                                AND identity=?
                            """,(identity,)).fetchone()

                            if exists:
                                decision["state"] = "campaign already recorded"
                                queue.rollback()

                            else:
                                parent = queue.execute("""
                                    SELECT 1 FROM jobs
                                    WHERE id=? AND state='finished'
                                """,(
                                    plan["source_identity"],
                                )).fetchone()

                                if parent is None:
                                    decision["state"] = (
                                        "source study no longer live"
                                    )
                                    queue.rollback()

                                else:
                                    status = distributed.admit(
                                        queue,plan
                                    )

                                    if status == "queued":

                                        queue.execute("""INSERT INTO genesis_campaign_admissions VALUES (?,?)""",
                                                      (identity,memory.encode(plan)))
                                        queue.commit()
                                        reconcile_admissions(archive,queue)

                                        admitted += 1

                                        decision["identity"] = identity
                                        decision["new_evaluation_days"] = (
                                            plan["new_evaluation_days"]
                                        )

                                    else:
                                        queue.rollback()

                                    decision["state"] = ("queued; waiting for preferred worker"
                                        if status=="queued" and worker not in available_workers(queue) else status)

                decisions.append(decision)

    result = {
        "policy": POLICY,
        "updated_at": time.time(),
        "new_campaigns": admitted,
        "decisions": decisions,
        "automatic_production_promotion": False
    }

    temporary = REPORT.with_suffix(".tmp")

    temporary.write_text(
        json.dumps(result,indent=2,allow_nan=False)
    )

    temporary.chmod(0o600)
    os.replace(temporary,REPORT)

    print("\n===== AUTONOMOUS SCIENTIFIC RESEARCH =====")
    print("New campaigns admitted:",admitted)

    for decision in decisions:
        print(
            decision["model"],
            "|",decision["preferred_worker"],
            "|",decision["state"]
        )

    print("Production promotion: DISABLED")

if __name__ == "__main__":
    main()
