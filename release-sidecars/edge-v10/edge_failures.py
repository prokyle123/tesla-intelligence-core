"""Bounded, development-only pressure signals and measured backlog estimates."""
from collections import Counter,defaultdict
import json
import math
import os
import statistics

POLICY = 'settled-production-failure-v1'
DAY = 86400


def questions(ledger, now):
    if ledger is None:
        return {}
    rows = defaultdict(dict)
    reasons = Counter()
    for row in ledger.execute("""SELECT id,scenario,label,status,reason,issued_at,session,
        signed_error_f,absolute_error_f,actual_f,low_f,high_f FROM thermal_issues
        WHERE resolved_at BETWEEN ? AND ? AND issued_at<? AND label IN ('h1','h3','h6')
        ORDER BY issued_at,id""",(now-7*DAY,now,now)):
        key=(row['scenario'],row['label'])
        if row['status']=='EXCLUDED':
            reasons[(key,row['reason'])]+=1
        if (row['status']!='SCORED' or not isinstance(row['absolute_error_f'],(float,int))
                or not isinstance(row['signed_error_f'],(float,int)) or not math.isfinite(row['absolute_error_f'])
                or not math.isfinite(row['signed_error_f']) or row['session']=='drive-boundary-unverified'):
            continue
        rows[key].setdefault(row['session'],row)
    result={}
    for (scenario,label), sessions in rows.items():
        evidence=list(sessions.values())
        if len(evidence)<2:
            continue
        errors=[r['absolute_error_f'] for r in evidence]
        intervals=[r['low_f']<=r['actual_f']<=r['high_f'] for r in evidence
                   if None not in (r['low_f'],r['high_f'],r['actual_f'])]
        question={'policy':POLICY,'scope':scenario,'horizon':label,'sessions':len(evidence),
                  'utc_days':len({int(r['issued_at']//DAY) for r in evidence}),'issue_ids':[r['id'] for r in evidence],
                  'mean_absolute_error_f':statistics.mean(errors),'max_absolute_error_f':max(errors),
                  'actual_minus_forecast_bias_f':statistics.mean(r['signed_error_f'] for r in evidence),
                  'interval_sample_count':len(intervals),'interval_coverage':statistics.mean(intervals) if intervals else None,
                  'exclusions':{reason:n for (key,reason),n in reasons.items() if key==(scenario,label)}}
        result[scenario,label]=question
    return result


def cost(db, now):
    """Measure useful compute separately from time waiting for a lease or power."""
    latest=db.execute("""SELECT capabilities FROM workers WHERE seen BETWEEN ? AND ?
                         ORDER BY seen DESC LIMIT 1""",(now-120,now)).fetchone()
    worker=json.loads(latest[0]) if latest else {}
    tier=worker.get('tier',0)
    plugged=worker.get('monitoring',{}).get('charging') in ('Charging','Full')
    configured=os.environ.get('GHOST_EDGE_CHARGING_BACKLOG_S','900')
    try:
        charging_goal=min(3600,max(900,int(configured)))
    except ValueError:
        charging_goal=900
    goal=charging_goal if plugged else (45 if tier>=2 else 15 if tier==1 else 0)
    samples=defaultdict(list)
    for kind,raw in db.execute("""SELECT kind,receipt FROM jobs WHERE state='finished' AND submitted>=?
                                  ORDER BY submitted DESC LIMIT 100""",(now-3*DAY,)):
        result=json.loads(raw)
        units=result.get('row_gradient_updates') or (result.get('train_rows',0)*result.get('steps',0))
        timing=result.get('compute_ns')
        if units and timing:
            samples[kind].append(timing/1e9/units)
    rate={kind:statistics.median(times) for kind,times in samples.items()}
    pending=Counter()
    estimate=0.
    executable=0.
    for kind,checkpoint,raw in db.execute("""SELECT j.kind,j.checkpoint,s.spec FROM jobs j
        LEFT JOIN edge_studies s USING(id) WHERE j.state IN ('queued','leased')"""):
        pending[kind]+=1
        if raw is None or kind not in rate:
            continue
        spec=json.loads(raw)
        model=spec['model']
        steps=model.get('epochs',len(model.get('families',{})))
        remaining=max(0,steps-checkpoint)*len(spec['rows'])*rate[kind]
        estimate+=remaining
        if tier >= (2 if kind=='train' else 1):
            executable+=remaining
    return {'target_compute_s':goal,'estimated_pending_compute_s':estimate,
            'estimated_executable_compute_s':executable,'jobs':dict(pending),'rate_sample_counts':{k:len(v) for k,v in samples.items()},
            'tier':tier,'plugged_reported':plugged}
