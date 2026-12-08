import copy
import json
import math
import sqlite3
import time
from pathlib import Path

import scientific_memory as memory
import scientific_reasoning as reasoning

POLICY = "genesis-feature-ablation-v1"

SOURCE = Path(
    "/var/lib/ghost-research-lab-pi/edge.sqlite3"
)

TARGETS = {
    "cold_pack_60m": "mobile",
    "cabin_temp_60m": "desktop"
}

GROUPS = {
    "without_ambient": {3,4,11,12,13,14,15},
    "without_states": {5,6,7,8,9,10,13,14,15},
    "without_interactions": {13,14,15},
    "without_gradient": {4,11,12,15},
    "without_forecast_delta": {2}
}

def build_families(indices, ridge):
    families = {
        "reference": {
            "indices": indices,
            "ridge": ridge
        }
    }

    seen = {tuple(indices)}

    for name, excluded in GROUPS.items():
        retained = [
            i for i in indices
            if i not in excluded
        ]

        if not retained:
            continue

        if tuple(retained) in seen:
            continue

        seen.add(tuple(retained))

        families[name] = {
            "indices": retained,
            "ridge": ridge
        }

    return families

def plans(archive):
    selected = {}

    for checksum,payload in archive.execute("""
        SELECT sha256,payload
        FROM evidence
        WHERE kind='study_assessment_v1'
    """):

        if memory.digest(payload)!=checksum:
            raise ValueError("Assessment checksum mismatch")

        a = json.loads(payload)

        if a.get("classification")!="promising_followup":
            continue

        model = a["model"]

        if model not in TARGETS:
            continue

        old = selected.get(model)

        if old is None or (
            a["gain_over_strongest_baseline"]
            > old["gain_over_strongest_baseline"]
        ):
            selected[model] = a

    output = []

    for model,a in selected.items():

        row = archive.execute("""
            SELECT payload FROM evidence
            WHERE kind='completed_study'
              AND identity=? AND sha256=?
        """,(
            a["source_identity"],
            a["source_sha256"]
        )).fetchone()

        if row is None:
            raise ValueError("Archived source missing")

        if memory.digest(row[0])!=a["source_sha256"]:
            raise ValueError("Source checksum mismatch")

        original = json.loads(row[0])

        spec = reasoning.unpack(original["spec"])

        evaluation = reasoning.unpack(
            original["calibration"]
        )

        family = spec["model"]["families"][
            a["best_candidate"]
        ]

        definitions = build_families(
            family["indices"],
            family["ridge"]
        )

        if len(definitions)<2:
            print(model,": insufficient distinct ablations")
            continue

        assert len(definitions)<=12
        assert spec["model"]["protocol"]==(
            "intelligence-residual-v1"
        )
        assert len(spec["model"]["columns"])==16
        assert 5<=len(spec["rows"])<=1024
        assert len(evaluation)>0

        for definition in definitions.values():

            indices = definition["indices"]

            assert 1<=len(indices)<=12
            assert len(set(indices))==len(indices)
            assert all(0<=i<16 for i in indices)

            assert .05<=definition["ridge"]<=2.0

            for row in spec["rows"]:
                assert len(row)==17
                assert math.isfinite(row[-1])
                assert all(
                    math.isfinite(row[i])
                    for i in indices
                )

            for row in evaluation:
                assert all(
                    math.isfinite(row[0][i])
                    for i in indices
                )

        identity = memory.digest(
            memory.encode({
                "policy": POLICY,
                "source": a["source_sha256"],
                "families": definitions,
                "worker": TARGETS[model]
            })
        )

        assignment = copy.deepcopy(spec)

        assignment["dataset"] = identity

        assignment["model"].update({
            "campaign": POLICY,
            "families": definitions,
            "worker_class": TARGETS[model],
            "tier": "A",
            "purpose": "exploratory",
            "parent": None,
            "question":
                "Which issue-time feature groups "
                "provide useful forecast correction?"
        })

        assignment["model"].pop(
            "reassigned_at",None
        )

        plan = {
            "policy": POLICY,
            "identity": identity,
            "model": model,
            "source_identity": a["source_identity"],
            "source_sha256": a["source_sha256"],
            "preferred_worker": TARGETS[model],
            "original_spec": spec,
            "assignment": assignment,
            "private_evaluation": evaluation,
            "evaluation_type":
                "reused_development_cohort",
            "production_eligible": False
        }

        output.append(plan)

    return output

def admit(queue, plan):
    identity = plan["identity"]
    spec = plan["assignment"]

    existing = queue.execute(
        "SELECT state FROM jobs WHERE id=?",
        (identity,)
    ).fetchone()

    if existing:
        return "already present: "+existing[0]

    parent = queue.execute("""
        SELECT s.*
        FROM edge_studies s
        JOIN jobs j ON j.id=s.id
        WHERE s.id=? AND j.state='finished'
    """,(plan["source_identity"],)).fetchone()

    if parent is None:
        return "blocked: live source study unavailable"

    if len(parent)!=11:
        raise ValueError(
            "Unexpected research study schema"
        )

    if parent[0]!=plan["source_identity"]:
        raise ValueError("Source identity mismatch")

    if json.loads(parent[7])!=plan["original_spec"]:
        raise ValueError("Live source specification changed")

    if json.loads(parent[8])!=plan["private_evaluation"]:
        raise ValueError("Live evaluation evidence changed")

    queue.execute("""
        INSERT INTO jobs(
            id,dataset,kind,profile,priority,parent
        ) VALUES(?,?,'study',0,150,NULL)
    """,(identity,identity))

    queue.execute("""
        INSERT INTO edge_studies
        VALUES(?,?,?,?,?,?,?,?,?,?,?)
    """,(
        identity,
        spec["scope"],
        spec["horizon"],
        time.time(),
        parent[4],
        parent[5],
        identity,
        json.dumps(
            spec,separators=(",",":"),
            allow_nan=False
        ),
        json.dumps(
            plan["private_evaluation"],
            separators=(",",":"),
            allow_nan=False
        ),
        "[]",
        "{}"
    ))

    return "queued"

def audit_prospective(archive):
    grouped = {}

    for checksum,payload in archive.execute("""
        SELECT sha256,payload
        FROM evidence
        WHERE kind='prospective_forecast_v1'
    """):

        if memory.digest(payload)!=checksum:
            raise ValueError("Forecast integrity failure")

        f = json.loads(payload)

        grouped.setdefault(
            f["plan"],[]
        ).append(f)

    print("\n===== NONOVERLAPPING EVIDENCE AUDIT =====")

    for name,forecasts in grouped.items():

        accepted = 0
        previous_end = float("-inf")

        for f in sorted(
            forecasts,
            key=lambda r:(r["target"],r["issued"])
        ):

            if f["issued"]>=previous_end:

                accepted += 1

                # Allow the permitted endpoint resolution
                # tolerance before accepting another window.
                previous_end = f["target"]+300

        print(
            name,
            "| captured:",len(forecasts),
            "| nonoverlapping windows:",accepted
        )

def selftest():
    families = build_families(
        [0,1,2,3,4,5,13],.20
    )

    assert len(families)>=2

    for name,fit in families.items():
        assert 0 in fit["indices"]

    assert 3 not in families[
        "without_ambient"
    ]["indices"]

    assert 5 not in families[
        "without_states"
    ]["indices"]

    assert len({
        tuple(v["indices"])
        for v in families.values()
    })==len(families)

    print("Feature ablation generation: PASS")
    print("Duplicate model prevention: PASS")

def main():

    selftest()

    with memory.connect() as archive:

        campaigns = plans(archive)

        for campaign in campaigns:
            memory.store(
                archive,
                "distributed_campaign_plan_v1",
                campaign["identity"],
                campaign
            )

        archive.commit()

        audit_prospective(archive)

    print("\n===== DISTRIBUTED RESEARCH ADMISSION =====")

    with sqlite3.connect(
        SOURCE.resolve().as_uri()+"?mode=rw",
        uri=True,timeout=10
    ) as queue:

        queue.execute("BEGIN IMMEDIATE")

        pending = queue.execute("""
            SELECT count(*) FROM jobs
            WHERE state IN ('queued','leased')
        """).fetchone()[0]

        if pending>8:
            print(
                "Existing backlog exceeds pilot limit:",
                pending
            )
        else:
            for plan in campaigns[:2]:

                status = admit(queue,plan)

                print(
                    plan["model"],
                    "| preferred worker:",
                    plan["preferred_worker"],
                    "| candidate families:",
                    len(plan["assignment"]["model"]["families"]),
                    "| training windows:",
                    len(plan["assignment"]["rows"]),
                    "| evaluation windows:",
                    len(plan["private_evaluation"]),
                    "|",status
                )

        queue.commit()

        print("\n===== RESEARCH WORKER AVAILABILITY =====")

        now = time.time()

        for seen,raw in queue.execute("""
            SELECT seen,capabilities FROM workers
        """):

            worker = json.loads(raw)

            group = worker.get("intelligence_class")

            if group not in ("mobile","desktop"):
                continue

            print(
                group,
                "| last seen seconds ago:",
                round(now-seen),
                "| compute tier:",
                worker.get("tier"),
                "| online:",now-seen<=120
            )

        print("\n===== CURRENT RESEARCH QUEUE =====")

        for row in queue.execute("""
            SELECT kind,state,count(*)
            FROM jobs GROUP BY kind,state
        """):
            print(row)

    print("\nScientific promotion: DISABLED")

if __name__=="__main__":
    main()
