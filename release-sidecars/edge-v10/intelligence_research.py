"""Development-only experiments on contemporaneous forecasts and measured endpoints."""
from collections import defaultdict
from contextlib import closing
import hashlib
import json
import math
import os
from pathlib import Path
import sqlite3
import statistics
from ghost_tesla_ai import thermal_recovery

POLICY = "intelligence-residual-v1"
DAY = 86400
SOURCE = Path("/var/lib/ghost-tesla-ai/ghost_ai.sqlite3")
TRIPS = Path(os.environ.get("GHOST_TRIP_EVIDENCE_DB",
                            "/var/lib/ghost-tesla-ai/trip-sequence/prediction-eval-v3.sqlite3"))
TARGETS = {
    "battery_level": ("soc", "percentage points", 20.0, 50.0, 0.0, 100.0),
    "usable_battery_level": ("soc", "percentage points", 20.0, 50.0, 0.0, 100.0),
    "battery_temp_c": ("battery_thermal", "°C", 20.0, 10.0, -60.0, 120.0),
    "inside_temp_c": ("cabin_thermal", "°C", 20.0, 10.0, -60.0, 90.0),
}
COLUMNS = ("bias", "initial", "forecast_delta", "ambient", "ambient_gradient", "plugged",
           "charging", "driving", "climate", "preconditioning", "heater", "positive_gradient",
           "negative_gradient", "charging_ambient", "driving_ambient", "climate_gradient")
SCHEMA = """
CREATE TABLE IF NOT EXISTS intelligence_opportunities(
  id TEXT PRIMARY KEY, domain TEXT NOT NULL, model_name TEXT NOT NULL,
  horizon INTEGER NOT NULL, updated REAL NOT NULL, state TEXT NOT NULL, evidence TEXT NOT NULL
);
"""


def encode(value):
    return json.dumps(value, separators=(",", ":"), allow_nan=False)


def identifier(value):
    return hashlib.sha256(encode(value).encode()).hexdigest()


def finite(value, default=None):
    return value if isinstance(value, (int, float)) and math.isfinite(value) else default


def evidence(source, now, reserved_by_domain=None):
    if not source.is_file():
        return []
    end = int(now // DAY) * DAY
    held = end - 3 * DAY
    with closing(sqlite3.connect(source.resolve().as_uri()+"?mode=ro", uri=True, timeout=2)) as db:
        db.row_factory = sqlite3.Row
        registry = {r["model_name"]:dict(r) for r in db.execute("""
            SELECT model_name,max(generation) latest,
              max(CASE WHEN promoted=1 THEN generation END) promoted,
              max(CASE WHEN promoted=1 THEN test_start_ts END) test_start,
              max(CASE WHEN promoted=1 THEN test_end_ts END) test_end
            FROM model_runs GROUP BY 1""")}
        groups = defaultdict(list)
        for field, (domain, units, scale, center, lower, upper) in TARGETS.items():
            for row in db.execute(f"""
                SELECT a.id,a.model_name,a.generation,a.horizon_minutes,a.predicted_at issued,
                  a.target_ts target,t.ts measured,a.predicted_value forecast,t.{field} actual,
                  s.{field} initial,s.outside_temp_c ambient,s.plugged_in,s.state,s.shift_state,
                  s.charging_state,s.climate_on,s.preconditioning,s.battery_heater_on
                FROM prediction_audit a JOIN telemetry s ON s.id=a.source_telemetry_id
                JOIN telemetry t ON t.id=a.actual_telemetry_id
                WHERE a.status='resolved' AND a.predicted_at>=? AND a.target_ts<?
                  AND t.ts<? AND a.target_field=? AND a.resolution_gap_seconds<=300
                  AND t.car_id=s.car_id AND s.source='tessie_api' AND t.source=s.source
                  AND abs(s.ts-a.predicted_at)<=1 AND t.ts>a.predicted_at
                  AND abs(t.ts-a.target_ts)<=300
                  AND abs(a.target_ts-a.predicted_at-60*a.horizon_minutes)<=1
                ORDER BY a.predicted_at,a.id
            """, (end-60*DAY, end, end, field)):
                day = int(row["issued"] // DAY)
                key = (domain, units, row["model_name"], row["horizon_minutes"])
                group = groups[key]
                production = registry.get(row["model_name"], {})
                reserved = (reserved_by_domain or {}).get(domain, ())
                last_day = int(max(row["target"], row["measured"])//DAY)
                if any(d in reserved for d in range(day,last_day+1)):
                    continue
                if production.get("test_start") and production.get("test_end") and (
                    row["issued"] <= production["test_end"] and row["measured"] >= production["test_start"]
                ):
                    continue
                if not all(finite(row[k]) is not None and lower <= row[k] <= upper
                           for k in ("actual", "forecast", "initial")):
                    continue
                if group and row["issued"] < group[-1][2]:
                    continue
                initial, forecast = row["initial"], row["forecast"]
                ambient = finite(row["ambient"])
                delta = None if ambient is None else (initial-ambient)/scale
                plugged = None if row["plugged_in"] is None else float(bool(row["plugged_in"]))
                charging = None if row["charging_state"] is None else float(str(row["charging_state"]).lower() == "charging")
                driving = None if row["shift_state"] is None and row["state"] is None else float(
                    row["shift_state"] in ("D","R") or str(row["state"]).lower()=="driving")
                climate, preconditioning, heater = (None if row[k] is None else float(bool(row[k])) for k in
                                                      ("climate_on", "preconditioning", "battery_heater_on"))
                x = [1.0, (initial-center)/scale, (forecast-initial)/scale,
                     None if ambient is None else ambient/20, delta, plugged, charging, driving, climate,
                     preconditioning, heater, None if delta is None else max(0,delta),
                     None if delta is None else min(0,delta), None if None in (charging,ambient) else charging*ambient/20,
                     None if None in (driving,ambient) else driving*ambient/20,
                     None if None in (climate,delta) else climate*delta]
                group.append((row["id"],row["issued"],max(row["target"],row["measured"]),day,
                              x,forecast,row["actual"],initial,row["generation"]))
    return [(key, [r for r in records if r[2]<held], registry.get(key[2],{})) for key, records in groups.items()]


def trip_evidence(source, now):
    """Use only already scored and reconciled trip SOC drops from the verified trip ledger."""
    if not source.is_file():
        return []
    from ghost_tesla_ai import trip_feedback_v4 as trip

    records = []
    seen = set()
    held = (int(now//DAY)-3)*DAY
    for row in trip.read_forecasts(source):
        if not trip.good_row(row,now) or trip.energy_error(row) is None:
            continue
        issued, start, end = (float(row[k]) for k in ("captured_at","actual_start_ts","actual_end_ts"))
        if start in seen or not held-60*DAY<=issued<end<held:
            continue
        seen.add(start)
        forecast = float(row["predicted_soc_drop"])
        phase = 2*math.pi*(issued%DAY)/DAY
        x = [1.0, None, forecast/20, math.sin(phase), math.cos(phase),
             None, None, None, None, None, None, None, None, None, None, None]
        records.append((row["id"],issued,end,int(start//DAY),x,forecast,row["actual_soc_drop"],0.0,None))
    key=("driving_energy","percentage points","trip_soc_consumption",0)
    return [(key,records,{})] if records else []


def families(rows, variant):
    columns = [i for i in range(1,len(COLUMNS)) if all(r[4][i] is not None for r in rows)
               and len({r[4][i] for r in rows}) > 1]
    control = [0, *(i for i in columns if i in (1,2))]
    environmental = control + [i for i in columns if i in (3,4,11,12)]
    states = control + [i for i in columns if i in (5,6,7,8,9,10)]
    interaction = list(dict.fromkeys(environmental+states+[i for i in columns if i>=13]))[:12]
    profiles = (("mean_bias",[0],.05),("control",control,.20),
                ("ambient",environmental,.20),("states",states,.20),
                ("interactions",interaction,.20),("strong_shrinkage",interaction,.80)) if variant=="initial" else (
                    ("control",control,.20),("local_low",interaction,.05),
                    ("local_medium",interaction,.10),("local_high",interaction,.40),
                    ("local_very_high",interaction,1.60))
    seen = set()
    result = {}
    for name, indices, penalty in profiles:
        signature = (tuple(indices),penalty)
        if signature not in seen:
            seen.add(signature)
            result[name] = {"indices":indices,"ridge":penalty}
    return result


def prepare(groups, now):
    candidates = []
    for (domain, units, model, horizon), records, registry in groups:
        days=sorted({r[3] for r in records})
        embargo=days[-max(2,len(days)//5)] if len(days)>2 else None
        development=[r for r in records if embargo and r[2]<embargo*DAY]
        dev_days=sorted({r[3] for r in development})
        cut=dev_days[len(dev_days)*2//3]*DAY if len(dev_days)>=6 else None
        train=[r for r in development if cut and r[2]<cut][-1024:]
        evaluation=[r for r in development if cut and r[1]>=cut]
        key=identifier([POLICY,domain,model,horizon])
        errors=[r[6]-r[5] for r in evaluation]
        info={"question":"Can issue-time state and ambient features correct the served model's historical residuals?",
              "units":units,"windows":len(records),"utc_days":len(days),"train_windows":len(train),
              "evaluation_windows":len(evaluation),"evaluation_days":len({r[3] for r in evaluation}),
              "reserved_days_from":embargo,"source":("scored trip ledger with verified arrival SOC drop"
                  if horizon==0 else "prediction_audit + measured Tessie endpoints within 300 s"),
              "production_mae":statistics.mean(map(abs,errors)) if errors else None,
              "actual_minus_forecast_bias":statistics.mean(errors) if errors else None,
              "latest_generation":registry.get("latest"),"promoted_generation":registry.get("promoted"),
              "backends":["ARM CPU","Desktop CPU","NVIDIA CUDA"],"tier":"A",
              "verify":"Pi stationarity certificate and day-balanced replay",
              "stop":"One chronological comparison and one distinct shrinkage follow-up per qualifying cohort"}
        valid=len({r[3] for r in train})>=3 and info["evaluation_days"]>=2 and len(train)>=5
        cohort=identifier([key,[r[0] for r in train],[r[0] for r in evaluation]])
        candidates.append((key,domain,model,horizon,info,cohort,train,evaluation,valid))
    return candidates


def plan(db, candidates, now, version, wire_schema):
    reassign(db,now)
    queues=backlog(db,now)
    refill={group:queue["estimated_remaining_s"] is None or queue["estimated_remaining_s"]<queue["low_s"]
            for group,queue in queues.items()}
    for key,domain,model,horizon,info,cohort,train,evaluation,valid in candidates:
        state="ready" if valid else "needs chronological development days after exclusions and reserves"
        assigned=None
        if valid:
            definitions=families(train+evaluation,"initial")
            if len(definitions)>=2:
                parent=identifier([cohort,"initial"])
                existing=db.execute("SELECT state,receipt FROM jobs WHERE id=?",(parent,)).fetchone()
                if existing is None:
                    assigned=("initial",parent,None,definitions)
                elif existing[0]=="finished":
                    receipt=json.loads(existing[1])
                    baseline=receipt["development_baselines"]["production"]["day_balanced_mae"]
                    best=min(m["day_balanced_mae"] for m in receipt["development_candidates"].values())
                    follow=families(train+evaluation,"followup")
                    child=identifier([cohort,"shrinkage"])
                    if best < baseline and baseline-best >= (.02 if info["units"]=="percentage points" else .03):
                        if db.execute("SELECT 1 FROM jobs WHERE id=?",(child,)).fetchone() is None:
                            assigned=("followup",child,parent,follow)
                        else:
                            state="comparison and justified follow-up admitted"
                    else:
                        state="initial comparison complete; no material development gain"
                else:
                    state="comparison admitted"
            else:
                state="insufficient varying issue-time predictors"
        if assigned:
            phase,job,parent,definitions=assigned
            # Thermal and cabin initial comparisons go to the desktop. The phone owns SOC and
            # independently investigates shrinkage after a useful desktop comparison.
            worker_class="desktop" if phase=="initial" and domain!="soc" else "mobile"
            queue=queues[worker_class]
            if not refill[worker_class] or (
                queue["estimated_remaining_s"] is not None and queue["estimated_remaining_s"]>=queue["high_s"]
            ):
                db.execute("INSERT OR REPLACE INTO intelligence_opportunities VALUES(?,?,?,?,?,?,?)",
                           (key,domain,model,horizon,now,"waiting for compute queue low-water mark",encode(info)))
                continue
            model_spec={"version":version,"protocol":POLICY,"feature_schema":"ghost-telemetry-1",
                        "tier":"A","purpose":"exploratory","campaign":"intelligence-"+phase,
                        "columns":(COLUMNS if horizon else ("bias","unused","predicted_soc_drop",
                            "utc_sin","utc_cos",*COLUMNS[5:])),"families":definitions,"domain":domain,
                        "source_model":model,"worker_class":worker_class,"units":info["units"],
                        "question":info["question"],"parent":parent}
            spec={"schema":wire_schema,"dataset":cohort,"kind":"study","scope":domain,
                  "horizon":("trip" if horizon==0 else f"h{horizon//60}" if horizon%60==0 else f"m{horizon}"),
                  "model":model_spec,"rows":[[*r[4],r[6]-r[5]] for r in train]}
            private=[[r[4],r[5],r[6],r[3],r[7]] for r in evaluation]
            if queue["seconds_per_unit"] is not None:
                queue["estimated_remaining_s"] += work_units(spec)*queue["seconds_per_unit"]
            queue["pending_assignments"]+=1
            priority=155+min(15,int(info["production_mae"] or 0))
            db.execute("INSERT INTO jobs(id,dataset,kind,profile,priority,parent) VALUES(?,?,'study',0,?,?)",
                       (job,cohort,priority,parent))
            db.execute("INSERT INTO edge_studies VALUES(?,?,?,?,?,?,?,?,?,?,?)",
                       (job,domain,spec["horizon"],now,train[-1][2],evaluation[-1][2],job,
                        encode(spec),encode(private),"[]","{}"))
            state="follow-up admitted" if parent else "comparison admitted"
        db.execute("INSERT OR REPLACE INTO intelligence_opportunities VALUES(?,?,?,?,?,?,?)",
                   (key,domain,model,horizon,now,state,encode(info)))
    # No forecast issue pairs are being inferred from a cumulative sensor counter.
    db.execute("INSERT OR REPLACE INTO intelligence_opportunities VALUES(?,?,?,?,?,?,?)",
               (identifier([POLICY,"trip_energy"]),"driving_energy","trip_energy_kwh",0,now,"waiting for evidence contract",
                encode({"question":"Can measured trip kWh be predicted from issue-time conditions?",
                        "source":"requires qualified trip boundaries and same-source energy-counter endpoints",
                        "tier":"A"})))


def verify(db, job, spec, payload, certify):
    weights=payload.get("solutions")
    bounds=certify(spec,weights)
    evaluation=json.loads(db.execute("SELECT calibration FROM edge_studies WHERE id=?",(job["id"],)).fetchone()[0])
    def score(predictions):
        days=defaultdict(list)
        errors=[]
        for row,prediction in zip(evaluation,predictions,strict=True):
            error=row[2]-prediction
            errors.append(error)
            days[row[3]].append(abs(error))
        return {"mae":statistics.mean(map(abs,errors)), "bias":statistics.mean(errors),
                "day_balanced_mae":statistics.mean(statistics.mean(rows) for rows in days.values()),
                "windows":len(errors),"utc_days":len(days)}
    model=spec["model"]
    return {"validation":"PI_INTELLIGENCE_CERTIFIED","tier":"A","prospective_eligible":False,
            "domain":model["domain"],"source_model":model["source_model"],"units":model["units"],
            "campaign":model["campaign"],"train_rows":len(spec["rows"]),"bounds":bounds,
            "reference_baseline":model.get("reference_baseline","production"),
            "work_units":work_units(spec),
            "development_baselines":{"production":score(row[1] for row in evaluation),
                                     ("zero_consumption" if spec["horizon"]=="trip" else "persistence"):
                                     score(row[4] for row in evaluation)},
            "development_candidates":{name:score(r[1]+math.fsum(r[0][idx]*w for idx,w in
                zip(fit["indices"],weights[name],strict=True)) for r in evaluation)
                for name,fit in model["families"].items()}}


def work_units(spec):
    return len(spec["rows"])*sum(len(fit["indices"])**2 for fit in spec["model"]["families"].values())


def prepare_recovery(archive, now):
    """Pair fixed physics and shrinkage against untouched evaluation days."""
    if not archive.execute("SELECT 1 FROM sqlite_master WHERE name='recovery_archives'").fetchone():
        return []
    rows=archive.execute("""SELECT result FROM recovery_archives a WHERE id=(
        SELECT id FROM recovery_archives b WHERE a.vehicle=b.vehicle AND a.state=b.state
        AND learned_at<=? AND json_extract(result,'$.policy')=? ORDER BY learned_at DESC,id LIMIT 1)
        ORDER BY state""",(now,thermal_recovery.POLICY))
    cases=[]
    for raw, in rows:
        report=json.loads(raw)
        if report['selected']=='insufficient':
            continue
        for hours in thermal_recovery.TIMES:
            earlier, later = [], []
            for stamp,age,pack,ambient,power,targets in report['visits']:
                target=next(((when,actual) for h,when,actual in targets if h==hours),None)
                if target is None:
                    continue
                when,actual=target
                base=pack+thermal_recovery.change(report['parameters'],hours,age,pack,ambient,power)
                features=[1.,(pack-55)/25,(ambient-45)/25,(pack-ambient)/25,power,
                          min(age*12,1.),(base-pack)/5]
                same_partition=when<report['training_end'] if stamp<report['training_end'] else True
                if same_partition:
                    (earlier if stamp<report['training_end'] else later).append(
                        [features,base,actual,int(stamp//DAY),pack])
            if len({r[3] for r in earlier})>=6 and len({r[3] for r in later})>=3 and len(later)>=6:
                cases.append((report['dataset'],report['state'],hours,earlier,later))
    return cases


def prepare_twin(archive, now):
    if not archive.execute("SELECT 1 FROM sqlite_master WHERE name='thermal_twin_experiments'").fetchone():
        return []
    reports = archive.execute("""SELECT report FROM thermal_twin_experiments a WHERE generation=(
        SELECT generation FROM thermal_twin_experiments b WHERE a.vehicle=b.vehicle AND a.regime=b.regime
        AND recorded_at<=? ORDER BY newest DESC,recorded_at DESC LIMIT 1)""", (now,))
    result = []
    for raw, in reports:
        report = json.loads(raw)
        for horizon, (training, development) in report.get('worker_studies', {}).items():
            if len({r[3] for r in training}) >= 6 and len({r[3] for r in development}) >= 3:
                result.append((report['generation'], report['regime'], int(horizon)/60, training, development))
    return result


def plan_recovery(db, cases, now, version, wire_schema, *, twin=False):
    db.execute("""UPDATE jobs SET state='superseded' WHERE state IN ('queued','leased') AND id IN (
        SELECT id FROM edge_studies WHERE json_extract(spec,'$.model.campaign')='post-drive-feature-discovery'
        AND json_extract(spec,'$.model.worker_class')='mobile' AND json_array_length(spec,'$.rows[0]')<>?)""",
        (len(COLUMNS)+1,))
    budgets=backlog(db,now)
    assigned=0
    for dataset,state,hours,earlier,later in cases:
        worker_class='mobile' if hours <= .25 else 'desktop'
        horizon=f'm{round(hours*60)}' if hours<1 else f'h{int(hours)}'
        legacy=identifier(['recovery-feature-discovery-v1',dataset,horizon])
        # Keep certified prior results. Replace unexecuted drafts with the
        # deployed mobile client's full-width intelligence wire schema.
        if not twin and db.execute("SELECT 1 FROM jobs WHERE id=? AND state='finished'",(legacy,)).fetchone():
            continue
        job=identifier(['thermal-twin-residual-v1' if twin else 'recovery-feature-discovery-v2',dataset,horizon])
        if db.execute("SELECT 1 FROM jobs WHERE id=?",(job,)).fetchone():
            continue
        if not twin:
            db.execute("""UPDATE jobs SET state='superseded' WHERE id=? AND state IN ('queued','leased')""",(legacy,))
        budget=budgets[worker_class]
        if budget["pending_assignments"]>=6:
            continue
        families={name:{"indices":indices,"ridge":penalty} for name,indices,penalty in (
            ("bias",[0],.12),("ambient_gradient",[0,3],.12),("issue_state",[0,1,2,4,5,6],.12),
            ("strong_shrinkage",[0,1,2,3,4,5,6],.75))}
        # The existing ridge wire protocol carries only the training residual targets.
        model={"version":version,"protocol":POLICY,"tier":"A","purpose":"exploratory",
               "feature_schema":"ghost-telemetry-1",
               "campaign":"thermal-twin-residual-v1" if twin else "post-drive-feature-discovery",
               "columns":["bias","pack","ambient","gradient","charge_input",
                          "issue_pack_change" if twin else "park_age","recovery_delta",
                          *[f"reserved_{i}" for i in range(7,len(COLUMNS))]],
               "families":families,"domain":"thermal_recovery","source_model":state,
               "reference_baseline":"frozen thermal twin" if twin else "frozen historical recovery dynamics",
               "worker_class":worker_class,"units":"°F","parent":None,
               "question":"Do issue-time recovery features improve held-out pack forecasts beyond frozen dynamics and persistence?"}
        spec={"schema":wire_schema,"dataset":dataset,"kind":"study","scope":"thermal_recovery",
              "horizon":horizon,"model":model,
              "rows":[[*r[0],*[0.]*(len(COLUMNS)-len(r[0])),r[2]-r[1]] for r in earlier]}
        if twin and db.execute("""SELECT 1 FROM jobs j JOIN edge_studies s USING(id)
            WHERE j.state IN ('queued','leased','finished') AND s.horizon=?
            AND json_extract(s.spec,'$.model.campaign')='thermal-twin-residual-v1'
            AND json_extract(s.spec,'$.rows')=? AND s.calibration=? LIMIT 1""",
            (horizon,encode(spec["rows"]),encode(later))).fetchone():
            continue
        db.execute("INSERT INTO jobs(id,dataset,kind,profile,priority) VALUES(?,?,'study',0,165)",(job,dataset))
        db.execute("INSERT INTO edge_studies VALUES(?,?,?,?,?,?,?,?,?,?,?)",
                   (job,'thermal_recovery',horizon,now,(earlier[-1][3]+1)*DAY,later[-1][3]*DAY,job,
                    encode(spec),encode(later),"[]","{}"))
        budget["pending_assignments"]+=1
        assigned+=1
    return assigned


def reassign(db, now):
    online=set()
    accepting=set()
    for raw, in db.execute("SELECT capabilities FROM workers WHERE seen>=?",(now-120,)):
        worker=json.loads(raw)
        group=worker.get("intelligence_class")
        if group in ("desktop","mobile"):
            online.add(group)
            if worker.get("tier",0)>=1:
                accepting.add(group)
    for job,raw in db.execute("""SELECT j.id,s.spec FROM jobs j JOIN edge_studies s USING(id)
          WHERE j.state='queued' AND s.created<=? AND json_extract(s.spec,'$.model.protocol')=?
          AND coalesce(json_extract(s.spec,'$.model.reassigned_at'),0)<=?""",(now-300,POLICY,now-300)).fetchall():
        spec=json.loads(raw)
        model=spec["model"]
        if model.get("campaign")==RTX_GRID:
            continue
        source=model["worker_class"]
        target="mobile" if source=="desktop" else "desktop"
        if source in online or target not in accepting:
            continue
        # A phone follow-up after a desktop fit retains its independent execution assignment.
        if model.get("parent") and target=="desktop":
            continue
        model.update(worker_class=target,reassigned_at=now,route_reason="preferred worker disconnected")
        db.execute("UPDATE edge_studies SET spec=? WHERE id=?",(encode(spec),job))


def backlog(db, now):
    classes = {"desktop":{"low_s":1800,"high_s":7200}, "mobile":{"low_s":15,"high_s":60}}
    for seen, capabilities in db.execute("SELECT seen,capabilities FROM workers WHERE seen>=?",(now-120,)):
        worker=json.loads(capabilities)
        group=worker.get("intelligence_class")
        if group not in classes:
            continue
        classes[group]["eligible"]=classes[group].get("eligible",False) or worker.get("tier",0)>0
        if group=="mobile":
            power_state=worker.get("monitoring",{}).get("charging","")
            external=power_state in ("Charging","Full") or power_state.startswith("Connected")
            if external and worker.get("tier",0)>=3:
                classes[group].update(low_s=900,high_s=3600)
    estimates=defaultdict(list)
    for raw in db.execute("""SELECT receipt FROM jobs WHERE state='finished'
          AND json_extract(receipt,'$.validation')='PI_INTELLIGENCE_CERTIFIED'
          ORDER BY submitted DESC LIMIT 128"""):
        receipt=json.loads(raw[0])
        units=receipt.get("work_units") or 0
        timing=receipt.get("compute_ns") or 0
        if units>0 and timing>0:
            estimates["desktop" if receipt["backend"] in ("Desktop CPU","NVIDIA CUDA") else "mobile"].append(timing/1e9/units)
    remaining=defaultdict(list)
    for raw,checkpoint in db.execute("""SELECT s.spec,j.checkpoint FROM jobs j JOIN edge_studies s USING(id)
          WHERE j.state IN ('queued','leased') AND json_extract(s.spec,'$.model.protocol')=?""",(POLICY,)):
        spec=json.loads(raw)
        count=len(spec["model"]["families"])
        remaining[spec["model"]["worker_class"]].append(work_units(spec)*max(0,count-checkpoint)/count)
    for group,data in classes.items():
        rates=estimates[group]
        data.update(pending_assignments=len(remaining[group]),rate_samples=len(rates),
                    seconds_per_unit=statistics.median(rates) if rates else None,
                    estimated_remaining_s=sum(remaining[group])*statistics.median(rates) if rates
                    else (None if remaining[group] else 0.0))
        for bound in ("low","high"):
            try:
                configured=float(os.environ.get(f"GHOST_{group.upper()}_INTELLIGENCE_{bound.upper()}_S",""))
                if 0<configured<=24*3600:
                    data[f"{bound}_s"]=configured
            except ValueError:
                pass
        data["high_s"]=max(data["low_s"],data["high_s"])
    return classes


# GHOST RTX development grid v1: bounded exploration, no production promotion.
RTX_GRID = "rtx-development-grid-v1"

def plan_rtx_grid(db, now):
    # Do not manufacture work unless a CUDA desktop is online and accepting.
    if not db.execute("""SELECT 1 FROM workers WHERE id LIKE 'rtx-laptop-%'
        AND seen>=? AND json_extract(capabilities,'$.tier')>0
        AND json_extract(capabilities,'$.training')='CUDA' LIMIT 1""",(now-120,)).fetchone():
        return 0
    pending=db.execute("""SELECT count(*) FROM jobs j JOIN edge_studies s USING(id)
        WHERE j.state IN ('queued','leased') AND json_extract(s.spec,'$.model.campaign')=?""",(RTX_GRID,)).fetchone()[0]
    capacity=min(4,8-pending)
    if capacity<=0:
        return 0
    created=0
    # Only previously certified desktop development studies; never load a holdout.
    cursor=db.execute("""SELECT j.id,j.dataset,s.scope,s.horizon,s.train_end,s.cutoff,s.spec,s.calibration
        FROM jobs j JOIN edge_studies s USING(id) WHERE j.state='finished'
        AND json_extract(j.receipt,'$.validation')='PI_INTELLIGENCE_CERTIFIED'
        AND json_extract(j.receipt,'$.prospective_eligible')=0
        AND json_extract(s.spec,'$.model.protocol')=?
        AND json_extract(s.spec,'$.model.worker_class')='desktop'
        AND json_extract(s.spec,'$.model.campaign') IN ('intelligence-initial','genesis-feature-ablation-v1',
             'post-drive-feature-discovery','thermal-twin-residual-v1','specialist-residual-v1')
        AND length(s.spec)<=2000000 AND length(s.calibration)<=2000000
        AND NOT EXISTS (SELECT 1 FROM jobs child JOIN edge_studies cs ON cs.id=child.id
            WHERE child.parent=j.id AND json_extract(cs.spec,'$.model.campaign')=?)
        ORDER BY CASE WHEN json_extract(s.spec,'$.model.campaign')='specialist-residual-v1' THEN 0 ELSE 1 END,s.created DESC,j.id LIMIT 64""",(POLICY,RTX_GRID))
    for parent,dataset,scope,horizon,train_end,cutoff,raw,calibration in cursor:
        original=json.loads(raw); model=original['model']; rows=original['rows']; cal=json.loads(calibration)
        if not (5<=len(rows)<=4096 and 4<=len(cal)<=4096 and len({r[3] for r in cal})>=2):
            continue
        width=len(rows[0])-1
        if not 1<=width<=32 or any(len(r)!=width+1 or finite(r[-1]) is None for r in rows):
            continue
        # Fix the candidate grid in advance; use only issue-time feature availability.
        # Do not select features or penalties from evaluation errors.
        if any(len(r)!=5 or not isinstance(r[0],list) for r in cal):
            continue
        indices=[i for i in range(width) if all(finite(r[i]) is not None for r in rows)
                 and all(i<len(r[0]) and finite(r[0][i]) is not None for r in cal)
                 and (i==0 or len({r[i] for r in rows})>1)][:12]
        if not indices or indices[0]!=0 or len(indices)<2:
            continue
        panel=identifier([RTX_GRID,scope,horizon,model.get('columns'),model.get('units'),rows,cal])
        if db.execute('SELECT 1 FROM jobs WHERE id=?',(panel,)).fetchone():
            continue
        old={(tuple(f['indices']),float(f['ridge'])) for f in model['families'].values()}
        definitions={}; seen=set(old)
        arms=[('full',indices),('bias',[0])]+[(f'omit_{i}',[k for k in indices if k!=i]) for i in indices[1:]]
        for name,cols in arms:
            for penalty in (.35,1.0,2.0):
                signature=(tuple(cols),penalty)
                if signature in seen: continue
                seen.add(signature)
                definitions[f'{name}_r{str(penalty).replace(".","_")}']={'indices':cols,'ridge':penalty}
                if len(definitions)>=32: break
            if len(definitions)>=32: break
        if len(definitions)<2: continue
        extension=dict(original)
        extension['model']=dict(model,campaign=RTX_GRID,worker_class='desktop',families=definitions,
            parent=parent,purpose='exploratory',tier='A',
            question='Predeclared feature ablations and ridge sensitivity on a previously used chronological development panel; not independent validation.')
        db.execute("INSERT INTO jobs(id,dataset,kind,profile,priority,parent) VALUES(?,?,'study',0,145,?)",(panel,dataset,parent))
        db.execute("INSERT INTO edge_studies VALUES(?,?,?,?,?,?,?,?,?,?,?)",(panel,scope,horizon,now,train_end,cutoff,panel,
                    encode(extension),calibration,'[]','{}'))
        created+=1
        if created>=capacity: break
    return created
