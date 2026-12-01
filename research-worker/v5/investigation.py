"""Bounded numerical follow-ups for persisted readiness hypotheses."""
import json
import statistics
import sqlite3

import worker
import qualification_export
import level1_evidence
import audit_research

SCHEMA="""
CREATE TABLE IF NOT EXISTS qualification_checkpoints (
    checked INTEGER PRIMARY KEY, ready_count INTEGER NOT NULL, review_manifest TEXT NOT NULL
);
CREATE TABLE IF NOT EXISTS investigation_actions (
    evidence TEXT PRIMARY KEY, domain TEXT NOT NULL, hypothesis TEXT NOT NULL,
    evaluated INTEGER NOT NULL, status TEXT NOT NULL, result TEXT NOT NULL
);
CREATE TABLE IF NOT EXISTS evidence_inventory (
    checked INTEGER PRIMARY KEY, windows_days INTEGER NOT NULL, counts TEXT NOT NULL
);
"""


def evaluate(db, hypothesis, domain, now=None):
    if hypothesis=='check_regime_bias':
        item=db.execute("""SELECT json_extract(metrics,'$.regimes'),
                           json_extract(metrics,'$.baseline.bias')
                           FROM audit_trials WHERE domain=? AND config='["bias",1]'
                           ORDER BY run_at DESC LIMIT 1""",(domain,)).fetchone()
        if item and item[0]:
            groups=json.loads(item[0])
            reliable={regime:dict(windows=values[0],baseline_mae=values[1],challenger_mae=values[2])
                      for regime,values in groups.items() if values[0]>=12}
            return ('measured' if len(reliable)>=2 else 'awaiting-comparable-conditions',
                    {'operating_conditions':reliable,'pooled_signed_bias':item[1]})
    if hypothesis=='check_interval_coverage':
        item=db.execute('SELECT metrics FROM calibration_trials WHERE domain=? ORDER BY created DESC LIMIT 1',
                        (domain,)).fetchone()
        if item:
            metrics=json.loads(item[0])
            return 'measured',metrics
    if hypothesis=='check_target_alignment' and now is not None and domain.startswith('truth/'):
        _,model,generation,_=domain.split('/')
        cohorts={}
        for tolerance in (60,300):
            for tag,rows in audit_research.truth_rows(audit_research.LIVE,model,int(generation),now,tolerance):
                if tag!=domain or not rows:
                    continue
                by_day={}
                for row in rows:
                    by_day.setdefault(int(row[0]//worker.DAY),[]).append(row[3]-row[4])
                cohorts[str(tolerance)]={'windows':len(rows),'days':len(by_day),
                    'mae':statistics.mean(statistics.mean(map(abs,day)) for day in by_day.values()),
                    'bias':statistics.mean(statistics.mean(day) for day in by_day.values())}
        supported=len(cohorts)==2 and all(x['days']>=7 and x['windows']>=20 for x in cohorts.values())
        return ('measured' if supported else 'awaiting-independent-alignment-replay',
                {'cohorts_by_max_gap_seconds':cohorts,'comparison':'matched source and generation; selection may differ'})
    return 'awaiting-evidence',{}


def actions(db, now):
    db.executescript(SCHEMA)
    row=db.execute("""
        SELECT a.evidence,a.domain,a.hypothesis FROM audit_investigations a
        LEFT JOIN investigation_actions i ON a.evidence=i.evidence
        WHERE a.hypothesis IN ('check_regime_bias','check_interval_coverage','check_target_alignment')
          AND (i.evidence IS NULL OR (i.status!='measured' AND i.evaluated<? AND
              (EXISTS(SELECT 1 FROM audit_trials t WHERE t.domain=a.domain AND t.run_at>i.evaluated)
               OR EXISTS(SELECT 1 FROM calibration_trials t WHERE t.domain=a.domain AND t.created>i.evaluated))))
          AND a.created>?
        ORDER BY a.created DESC LIMIT 1
    """,(now-worker.DAY,now-21*worker.DAY)).fetchone()
    if row:
        identifier,domain,hypothesis=row
        status,result=evaluate(db,hypothesis,domain,now)
        db.execute('INSERT OR REPLACE INTO investigation_actions VALUES (?,?,?,?,?,?)',
                   (identifier,domain,hypothesis,now,status,worker.canonical(result).decode()))


def inventory(db, live, now):
    recent=db.execute("SELECT 1 FROM evidence_inventory WHERE checked>? LIMIT 1",
                      (now-worker.DAY,)).fetchone()
    if not recent or not db.execute("SELECT 1 FROM sqlite_schema WHERE name='level1_closed_evidence'").fetchone():
        level1_evidence.collect(db,live,now)
    if recent:
        return
    # Count available fields on already stored Tesla-source rows only.
    source=sqlite3.connect(live.as_uri()+'?mode=ro',uri=True,timeout=2)
    try:
        counts=source.execute("""
            SELECT count(*),count(battery_temp_c),count(inside_temp_c),count(outside_temp_c),
                   count(battery_level),count(odometer_km),count(lifetime_energy_used_kwh),
                   count(CASE WHEN charge_energy_added_kwh>0 THEN 1 END),
                   count(CASE WHEN charger_actual_current>0 AND charger_voltage>0 THEN 1 END),
                   count(CASE WHEN preconditioning=1 THEN 1 END),count(energy_remaining_kwh)
            FROM telemetry INDEXED BY idx_telemetry_source_ts
            WHERE source='tessie_api' AND ts>=?
        """,(now-30*worker.DAY,)).fetchone()
    finally:
        source.close()
    names=('source_rows','pack_temperature','cabin_temperature','ambient_temperature','soc','odometer',
            'lifetime_energy_counter','positive_charge_counter','positive_ac_voltage_and_current',
            'preconditioning_active','energy_remaining_signal')
    db.execute('INSERT INTO evidence_inventory VALUES (?,?,?)',
               (now,30,worker.canonical(dict(zip(names,counts))).decode()))


def qualification(db, state, recorder, now):
    if db.execute("SELECT 1 FROM qualification_checkpoints WHERE checked>? LIMIT 1",
                  (now-worker.DAY,)).fetchone():
        return
    proposal=qualification_export.export(state,recorder,now)
    db.execute("INSERT INTO qualification_checkpoints VALUES (?,?,?)",
               (now,len(proposal['records']),worker.canonical(proposal).decode()))
