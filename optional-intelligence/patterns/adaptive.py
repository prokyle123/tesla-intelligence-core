#!/usr/bin/env python3
"""GHOST production adaptive anomaly memory (stdlib only).

Uses verified, time-separated telemetry-derived windows. Learns robust,
condition-matched reference distributions and tracks future independent
observations. A return to baseline is an observed outcome, NOT confirmation
of a mechanical cause or of a language-model hypothesis.

Only writes to its dedicated SQLite database beside the pattern journal.
Never alters Tesla telemetry, neural weights, vehicle state or controls.
"""

from __future__ import annotations

import datetime as dt
import hashlib
import json
import math
from pathlib import Path
import sqlite3
import statistics
import time


SCHEMA = """
CREATE TABLE IF NOT EXISTS samples (
    sample_id TEXT PRIMARY KEY,
    metric TEXT NOT NULL,
    context_key TEXT NOT NULL,
    context_json TEXT NOT NULL,
    source_ts REAL NOT NULL,
    observed REAL NOT NULL,
    baseline REAL,
    baseline_count INTEGER NOT NULL,
    reference_days INTEGER NOT NULL,
    robust_sigma REAL,
    deviation REAL,
    label TEXT NOT NULL,
    created_at REAL NOT NULL
);
CREATE INDEX IF NOT EXISTS samples_metric_ts ON samples(metric,source_ts);
CREATE TABLE IF NOT EXISTS cases (
    case_id TEXT PRIMARY KEY,
    metric TEXT NOT NULL,
    context_key TEXT NOT NULL,
    first_seen REAL NOT NULL,
    last_seen REAL NOT NULL,
    status TEXT NOT NULL,
    abnormal_windows INTEGER NOT NULL,
    normal_followups INTEGER NOT NULL,
    last_outcome TEXT NOT NULL,
    latest_evidence_json TEXT NOT NULL
);
CREATE INDEX IF NOT EXISTS cases_seen ON cases(last_seen);
CREATE TABLE IF NOT EXISTS scan_runs (
    run_ts REAL PRIMARY KEY,
    evaluated INTEGER NOT NULL,
    new_abnormal INTEGER NOT NULL,
    resolved INTEGER NOT NULL
);
"""


def finite(value):
    if value is None or isinstance(value, bool):
        return None
    try:
        v = float(value)
        return v if math.isfinite(v) else None
    except (ValueError, TypeError):
        return None


def stable_id(*parts):
    return hashlib.sha256("|".join(map(str, parts)).encode()).hexdigest()[:24]


def day(ts):
    return dt.datetime.fromtimestamp(ts, dt.timezone.utc).date().isoformat()


def sample(metric, ts, value, context, identity):
    if finite(ts) is None or finite(value) is None:
        return None
    return {"id": stable_id(metric, identity), "metric": metric,
            "ts": float(ts), "value": float(value), "context": context}


def charging_samples(windows):
    out = []
    for w in windows:
        amperage = finite(w.get("current_a"))
        soc = finite(w.get("soc_start"))
        rate = finite(w.get("gain_pp_per_hour"))
        end = finite(w.get("end_ts"))
        if None in (amperage, soc, rate, end) or not (0 < amperage <= 80 and 0 < rate <= 25):
            continue
        context = {"amps": amperage, "soc": soc,
                   "ambient": finite(w.get("ambient_f")), "l1": bool(w.get("l1"))}
        s = sample("charge_gain_pph", end, rate, context,
                   (round(float(w.get("start_ts") or 0)), round(end)))
        if s: out.append(s)
    return out


def trip_samples(trips):
    out = []
    for t in trips:
        distance = finite(t.get("distance_mi"))
        rate = finite(t.get("wh_per_mi"))
        end = finite(t.get("end_ts"))
        if None in (distance, rate, end) or not (5 <= distance <= 500 and 70 <= rate <= 900):
            continue
        context = {"distance": distance, "ambient": finite(t.get("outside_f"))}
        s = sample("trip_wh_per_mi", end, rate, context,
                   (round(float(t.get("start_ts") or 0)), round(end)))
        if s: out.append(s)
    return out


def parked_samples(rows):
    """Independent hourly parked/unplugged/no-HVAC temperature differences.

    Deliberately excludes hours containing any movement, heater, cabin climate,
    or plugged-in sample. This does not assume what happened between readings.
    """
    hours = {}
    for row in rows:
        ts = finite(row.get("ts"))
        pack = finite(row.get("battery_temp_c"))
        outside = finite(row.get("outside_temp_c"))
        if None in (ts, pack, outside):
            continue
        hours.setdefault(int(ts // 3600), []).append(row)
    out = []
    for key, group in sorted(hours.items()):
        group.sort(key=lambda r: float(r["ts"]))
        if len(group) < 3:
            continue
        if any(finite(r.get("speed_kmh")) is None or
               finite(r.get("speed_kmh")) > 1 or
               r.get("plugged_in") is None or bool(r.get("plugged_in")) or
               r.get("battery_heater_on") is None or bool(r.get("battery_heater_on")) or
               r.get("climate_on") is None or bool(r.get("climate_on")) for r in group):
            continue
        a, b = group[0], group[-1]
        hours_elapsed = (float(b["ts"]) - float(a["ts"])) / 3600
        if not 0.6 <= hours_elapsed <= 1.0:
            continue
        a_pack, b_pack = finite(a.get("battery_temp_c")), finite(b.get("battery_temp_c"))
        a_ambient, b_ambient = finite(a.get("outside_temp_c")), finite(b.get("outside_temp_c"))
        if None in (a_pack, b_pack, a_ambient, b_ambient):
            continue
        if abs(a_ambient - b_ambient) > 5.5:
            continue
        a_soc, b_soc = finite(a.get("battery_level")), finite(b.get("battery_level"))
        if a_soc is not None and b_soc is not None and abs(a_soc - b_soc) > 2:
            continue
        value = (b_pack - a_pack) * 1.8 / hours_elapsed
        if abs(value) > 30:
            continue
        context = {"ambient": (a_ambient + b_ambient) * .9 + 32,
                   "pack": a_pack * 1.8 + 32}
        s = sample("park_pack_f_per_hour", float(b["ts"]), value, context, key)
        if s: out.append(s)
    return out


def model_samples(audits):
    out = []
    for r in audits:
        if r.get("status") != "resolved":
            continue
        val = finite(r.get("abs_error"))
        ts = finite(r.get("resolved_at"))
        name = str(r.get("model_name") or "")
        if None in (val, ts) or not name or not 0 <= val < 1e6:
            continue
        # Model names are treated as categorical identities, never prompts.
        name = name[:70]
        s = sample("model_abs_error", ts, val, {"model": name},
                   (name, r.get("id", ts)))
        if s: out.append(s)
    return out


def context_key(s):
    c = s["context"]
    m = s["metric"]
    if m == "charge_gain_pph":
        return f"L1{int(c['l1'])}-A{int(c['amps']//4)*4}-SOC{int(c['soc']//20)*20}"
    if m == "trip_wh_per_mi":
        return f"D{int(c['distance']//15)*15}"
    if m == "park_pack_f_per_hour":
        return f"AMB{int(c['ambient']//15)*15}-PACK{int(c['pack']//15)*15}"
    return stable_id(c.get("model", "unknown"))


def comparable(s, old):
    if s["metric"] != old["metric"]:
        return False
    a, b = s["context"], old["context"]
    m = s["metric"]
    if m == "charge_gain_pph":
        return (a["l1"] == b["l1"] and abs(a["amps"] - b["amps"]) <= 2 and
                abs(a["soc"] - b["soc"]) <= 20 and
                a["ambient"] is not None and b["ambient"] is not None and
                abs(a["ambient"] - b["ambient"]) <= 18)
    if m == "trip_wh_per_mi":
        return (abs(a["distance"] - b["distance"]) <= max(5, a["distance"] * .25) and
                a["ambient"] is not None and b["ambient"] is not None and
                abs(a["ambient"] - b["ambient"]) <= 15)
    if m == "park_pack_f_per_hour":
        return abs(a["ambient"] - b["ambient"]) <= 12 and abs(a["pack"] - b["pack"]) <= 12
    return a["model"] == b["model"]


def baseline(s, previous):
    # Hold out the current window AND preceding three hours. Never use a
    # future measurement to evaluate an earlier sample.
    references = [r for r in previous if r["ts"] < s["ts"] - 3 * 3600 and
                  r["id"] != s["id"] and comparable(s, r)]
    n = len(references)
    days = len({day(r["ts"]) for r in references})
    minimum = 25 if s["metric"] == "model_abs_error" else 6
    min_days = 3
    if n < minimum or days < min_days:
        return None, n, days, None
    values = [r["value"] for r in references]
    center = statistics.median(values)
    mad = statistics.median(abs(v - center) for v in values)
    return center, n, days, max(1.4826 * mad, 0.01)


def is_anomalous(s, center, sigma):
    if center is None or sigma is None:
        return False
    v, m = s["value"], s["metric"]
    if m == "charge_gain_pph":
        return v < center - max(.25, .23 * center, 3 * sigma)
    if m == "trip_wh_per_mi":
        return v > center + max(60, .3 * center, 3 * sigma)
    if m == "park_pack_f_per_hour":
        return abs(v - center) > max(1.3, 3 * sigma)
    return v > center + max(1.0, 1.5 * center, 3 * sigma)


LABELS = {
    "charge_gain_pph": ("Charging gain deviated from learned comparable sessions", "pp/h",
                       "Compare charging input, current limit, pack temperature and accessory loads."),
    "trip_wh_per_mi": ("Drive energy deviated from learned comparable trips", "Wh/mi",
                       "Compare speed, route, traffic, weather and HVAC; cause is unknown."),
    "park_pack_f_per_hour": ("Parked pack temperature change deviated from learned history", "°F/h",
                             "Check later stationary samples and whether conditions remained comparable."),
    "model_abs_error": ("Prediction error deviated from this model's learned history", "model units",
                        "Check fresh resolved targets and whether operating conditions changed."),
}


def case_evidence(s, center, sigma, n, days):
    title, unit, next_check = LABELS[s["metric"]]
    return {"observed": round(s["value"], 3), "historical_median": round(center, 3),
            "difference": round(s["value"] - center, 3),
            "robust_sigma": round(sigma, 3), "reference_windows": n,
            "reference_days": days, "unit": unit,
            "metric": s["metric"], "context": context_key(s),
            "next_check": next_check, "title": title}


def _event(cid, s, evidence, repeats, status):
    name, _, next_check = LABELS[s["metric"]]
    label = "Repeated" if repeats >= 2 else "New"
    if status == "resolved":
        label = "Returned to baseline"
    return {"id": stable_id(cid, day(s["ts"]), status),
            "kind": "adaptive_" + s["metric"],
            "title": f"{label}: {name}",
            "severity": "info" if status == "resolved" else "watch",
            "confidence": "repeated_observation" if repeats >= 2 else "initial_observation",
            "evidence": {k: v for k, v in evidence.items() if k not in ("title", "next_check")},
            "hypothesis": ("Independent later measurements returned to the learned comparison band; "
                           "the original cause remains unverified." if status == "resolved" else
                           "A measured deviation from comparable history was detected; cause is unverified."),
            "next_check": next_check,
            "anchor_ts": s["ts"],
            "learning_status": status,
            "case_id": cid}


def analyze(path, windows, trips, rows, audits, now=None):
    """Idempotent update of the production discovery learner.

    All source samples must be independently observed and may be passed in
    chronological or reverse order. The caller retains exclusive control of
    the read-only telemetry connection.
    """
    now = time.time() if now is None else float(now)
    path = Path(path)
    path.parent.mkdir(parents=True, exist_ok=True)
    all_samples = charging_samples(windows) + trip_samples(trips)
    all_samples += parked_samples(rows) + model_samples(audits)
    all_samples = sorted({s["id"]: s for s in all_samples}.values(), key=lambda x: x["ts"])
    # Only act on independent observations from the past 36 hours. Historical
    # observations still contribute to baselines but never cause old alerts.
    recent = [s for s in all_samples if 0 <= now - s["ts"] <= 36 * 3600]
    # Frequent prediction-audit rows must not starve sparse charging, parked
    # or completed-trip windows when the collector has been running all day.
    per_metric = {"charge_gain_pph":30,"trip_wh_per_mi":30,
                  "park_pack_f_per_hour":30,"model_abs_error":40}
    taken={m:0 for m in per_metric}
    candidates=[]
    for s in reversed(recent):
        metric=s["metric"]
        if taken[metric] < per_metric[metric]:
            candidates.append(s)
            taken[metric]+=1
    candidates.sort(key=lambda s:s["ts"])
    created, new_bad, resolved = 0, 0, 0
    event_by_case = {}
    with sqlite3.connect(str(path), timeout=5) as db:
        db.row_factory = sqlite3.Row
        db.execute("PRAGMA busy_timeout=3000")
        db.executescript(SCHEMA)
        learned = []
        for r in db.execute("""SELECT sample_id,metric,source_ts,observed,context_json
                             FROM samples WHERE label IN ('normal','insufficient_history')
                             AND source_ts >= ? ORDER BY source_ts DESC LIMIT 12000""",
                            (now - 120 * 86400,)):
            try:
                learned.append({"id":r["sample_id"],"metric":r["metric"],
                                "ts":r["source_ts"],"value":r["observed"],
                                "context":json.loads(r["context_json"])})
            except (TypeError,ValueError):
                continue
        # Extend the 35-day source window with validated historical observations
        # carried between scans. Do not use previously flagged anomalies as
        # normal reference points.
        flagged = {r[0] for r in db.execute("SELECT sample_id FROM samples WHERE label='abnormal'")}
        reference_pool = {s["id"]:s for s in learned}
        reference_pool.update({s["id"]:s for s in all_samples if s["id"] not in flagged})
        reference_pool = sorted(reference_pool.values(),key=lambda x:x["ts"])
        existing = {r[0] for r in db.execute("SELECT sample_id FROM samples WHERE source_ts>=?",
                                            (now - 40 * 3600,))}
        for s in candidates:
            if s["id"] in existing:
                continue
            center, count, days, sigma = baseline(s, reference_pool)
            label = "insufficient_history" if center is None else (
                "abnormal" if is_anomalous(s, center, sigma) else "normal")
            key = context_key(s)
            db.execute("""INSERT OR IGNORE INTO samples
                       (sample_id,metric,context_key,context_json,source_ts,observed,baseline,
                        baseline_count,reference_days,robust_sigma,deviation,label,created_at)
                       VALUES(?,?,?,?,?,?,?,?,?,?,?,?,?)""",
                       (s["id"],s["metric"],key,json.dumps(s["context"],sort_keys=True),
                        s["ts"],s["value"],center,
                        count,days,sigma,s["value"]-center if center is not None else None,
                        label,now))
            created += 1
            if label == "insufficient_history":
                continue
            cid = stable_id(s["metric"], key)
            old = db.execute("SELECT * FROM cases WHERE case_id=?", (cid,)).fetchone()
            evidence = case_evidence(s, center, sigma, count, days)
            if label == "abnormal":
                seen = (int(old["abnormal_windows"]) if old else 0) + 1
                db.execute("""INSERT INTO cases
                    (case_id,metric,context_key,first_seen,last_seen,status,
                     abnormal_windows,normal_followups,last_outcome,latest_evidence_json)
                    VALUES(?,?,?,?,?,'active',?,0,'awaiting_followup',?)
                    ON CONFLICT(case_id) DO UPDATE SET last_seen=excluded.last_seen,
                    status='active',abnormal_windows=excluded.abnormal_windows,
                    normal_followups=0,last_outcome='awaiting_followup',
                    latest_evidence_json=excluded.latest_evidence_json""",
                    (cid,s["metric"],key,s["ts"],s["ts"],seen,json.dumps(evidence)))
                event_by_case[cid] = _event(cid,s,evidence,seen,"active")
                new_bad += 1
            elif old and old["status"] == "active" and s["ts"] > old["last_seen"]:
                followups = int(old["normal_followups"]) + 1
                done = followups >= 2
                db.execute("""UPDATE cases SET normal_followups=?,status=?,last_seen=?,
                             last_outcome=?,latest_evidence_json=? WHERE case_id=?""",
                           (followups,"resolved" if done else "active",s["ts"],
                            "returned_to_baseline" if done else "first_normal_followup",
                            json.dumps(evidence),cid))
                if done:
                    event_by_case[cid] = _event(cid,s,evidence,int(old["abnormal_windows"]),"resolved")
                    resolved += 1
        db.execute("INSERT OR REPLACE INTO scan_runs VALUES(?,?,?,?)",(now,created,new_bad,resolved))
        db.execute("DELETE FROM scan_runs WHERE run_ts<?",(now-120*86400,))
        case_rows = db.execute("""SELECT * FROM cases ORDER BY last_seen DESC LIMIT 20""").fetchall()
        aggregate = db.execute("""SELECT COUNT(*) total,
            SUM(CASE WHEN label='normal' THEN 1 ELSE 0 END) normal,
            SUM(CASE WHEN label='abnormal' THEN 1 ELSE 0 END) abnormal
            FROM samples""").fetchone()
        all_statuses=dict(db.execute("SELECT status,COUNT(*) FROM cases GROUP BY status").fetchall())
        db.commit()
    cards = []
    for r in case_rows:
        evidence = json.loads(r["latest_evidence_json"])
        cards.append({"case_id":r["case_id"],"metric":r["metric"],
                      "status":r["status"],"first_seen":r["first_seen"],
                      "last_seen":r["last_seen"],"independent_abnormal_windows":r["abnormal_windows"],
                      "normal_followups":r["normal_followups"],
                      "last_outcome":r["last_outcome"],
                      "title":evidence["title"],"evidence":evidence})
    summary = {"status":"learning", "version":"adaptive-v1",
               "new_eligible_windows":created,"new_abnormal_windows":new_bad,
               "newly_resolved_cases":resolved,
               "learned_samples":aggregate["total"],
               "qualified_normal_samples":aggregate["normal"] or 0,
               "qualified_abnormal_samples":aggregate["abnormal"] or 0,
               "active_cases":all_statuses.get("active",0),
               "resolved_cases":all_statuses.get("resolved",0),
               "cases":cards[:12],
               "limitations":"Observational deviations, not diagnoses or verified mechanical causes. Qwen weights are unchanged."}
    return list(event_by_case.values()), summary


def prior_cases(path):
    """Snapshot past cases before processing the current scan for Qwen context."""
    path=Path(path)
    if not path.is_file():
        return {"cases":[]}
    with sqlite3.connect(f"file:{path}?mode=ro", uri=True, timeout=3) as db:
        db.row_factory=sqlite3.Row
        db.execute("PRAGMA query_only=ON")
        rows=db.execute("""SELECT metric,status,abnormal_windows,last_outcome
                           FROM cases ORDER BY last_seen DESC LIMIT 20""").fetchall()
        return {"cases":[{"metric":r["metric"],"status":r["status"],
                          "independent_abnormal_windows":r["abnormal_windows"],
                          "last_outcome":r["last_outcome"]} for r in rows]}


def historical_context(summary, current_events, journal=(), limit=3):
    """Compact, non-numeric historical evidence for safe Qwen retrieval."""
    kinds = {e.get("kind", "") for e in current_events}
    candidates = []
    for case in summary.get("cases", []):
        kind = "adaptive_" + case["metric"]
        if kinds and kind not in kinds:
            continue
        repeat = case["independent_abnormal_windows"]
        candidates.append({"kind":kind, "status":case["status"],
                           "recurrence":"persistent" if repeat >= 3 else "repeated" if repeat >= 2 else "once",
                           "observed_outcome":case["last_outcome"],
                           "evidence_type":"previous verified telemetry windows"})
    for old in journal:
        if old.get("kind") in kinds and not old.get("kind", "").startswith("adaptive_"):
            candidates.append({"kind":old["kind"], "status":old.get("status","candidate"),
                               "recurrence":"repeated" if old.get("times_seen",0)>=2 else "once",
                               "observed_outcome":"not_independently_verified",
                               "evidence_type":"prior rule-based finding"})
    unique = {}
    for c in candidates:
        unique.setdefault(c["kind"], c)
    return [{"id":"H"+str(i+1),**c} for i,c in enumerate(list(unique.values())[:limit])]
