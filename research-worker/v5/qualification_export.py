"""Produce review-only thermal manifests using fixed, disjoint validation periods."""
from collections import defaultdict
from contextlib import closing
import json
from pathlib import Path
import sqlite3

import thermal_governance
import worker

POLICY='ghost-v5-passive-thermal-1'
STATE=Path('/var/lib/ghost-tesla-research-v5/research.sqlite3')
RECORDER=Path('/var/lib/ghost-tesla-ai/calibration/forecast_observations.sqlite3')


def minimum_cohort(rows, assessor):
    days=set()
    sessions=set()
    collected=[]
    for row in assessor.nonoverlap(rows):
        collected.append(row)
        days.add(int(row['issued_at']//worker.DAY))
        sessions.add(row['session_start'])
        if len(collected)>=assessor.MIN_WINDOWS and len(days)>=assessor.MIN_DAYS and len(sessions)>=assessor.MIN_SESSIONS:
            return collected
    return []


def review(rows, assessor, now):
    rows=[row for row in rows if row['frozen_at']<row['issued_at'] and
          row['learned_at']<=now and row['session_start'] is not None]
    calibration=minimum_cohort(rows,assessor)
    if not calibration:
        return []
    cut1=max(row['learned_at'] for row in calibration)
    used={row['session_start'] for row in calibration}
    earlier=minimum_cohort([row for row in rows if row['issued_at']>cut1 and
                            row['session_start'] not in used],assessor)
    if not earlier:
        return []
    cut2=max(row['learned_at'] for row in earlier)
    used.update(row['session_start'] for row in earlier)
    live=minimum_cohort([row for row in rows if row['issued_at']>cut2 and
                         row['session_start'] not in used],assessor)
    if not live:
        return []
    width=thermal_governance.interval(calibration,cut1+1,assessor)
    if width is None or not .1<=width<=30:
        return []
    reports=[]
    for group in (earlier,live):
        sample=[]
        for row in group:
            model_value=row['corrected_f']
            sample.append(dict(row,car_id='scoped-vehicle',corrected_low_f=model_value-width,
                               corrected_high_f=model_value+width))
        score=assessor.assess(sample)
        if score['state']!='qualified_shadow':
            return []
        reports.append(score)
    return width,reports


def export(state=STATE,recorder=RECORDER,now=None):
    if now is None:
        import time
        now=int(time.time())
    cohorts=defaultdict(list)
    records=[]
    with closing(sqlite3.connect(state.as_uri()+'?mode=ro',uri=True,timeout=2)) as db,             closing(sqlite3.connect(recorder.as_uri()+'?mode=ro',uri=True,timeout=2)) as lifetime:
        db.row_factory=sqlite3.Row
        for row in db.execute("""SELECT g.*,m.coefficients,m.job_id FROM governed_thermal g
                              JOIN shadow_models m USING(domain)
                              WHERE g.status='SCORED' AND g.horizon IN (3,6)
                                AND g.band!='unknown' AND g.frozen_at=m.frozen_at
                              ORDER BY g.issued_at,g.forecast_id"""):
            cohorts[(row['domain'],row['source'],row['band'],row['job_id'])].append(row)
        lifetime.row_factory=sqlite3.Row
        if db.execute("SELECT 1 FROM sqlite_schema WHERE name='optimizer_shadow'").fetchone():
            with closing(sqlite3.connect(thermal_governance.PRIMARY.as_uri()+'?mode=ro',uri=True,timeout=2)) as live:
                live.row_factory=sqlite3.Row
                append_optimized_cohorts(db,lifetime,live,cohorts)
        if cohorts:
            assessor=thermal_governance.existing_assessor()
            occupied=set()
            for (domain,source,band,_generation),rows in cohorts.items():
                if (domain,source,band) in occupied:
                    continue
                decision=review(rows,assessor,now)
                if not decision:
                    continue
                first=rows[0]
                car=lifetime.execute('SELECT car_id FROM observations WHERE id=?',
                                     (first['forecast_id'],)).fetchone()
                if not car or worker.digest(str(car[0]))[:12]!=domain.rsplit('/',1)[-1]:
                    continue
                occupied.add((domain,source,band))
                width,(historical,prospective)=decision
                records.append({'vehicle_key':worker.digest(str(car[0])),'scenario':domain.split('/')[0],
                                'hours':int(first['horizon']),'source':source,'band':band,
                                'generation':first['job_id'][:20],'coefficients':json.loads(first['coefficients']),
                                'half_width_f':width,'historical':historical,'prospective':prospective,
                                'approved_at':now})
    manifest={'policy':POLICY,'records':records}
    return dict(manifest,sha256=worker.digest(manifest))


def append_optimized_cohorts(db, recorder, live, cohorts):
    entries=db.execute("""
        SELECT s.*,c.frozen,c.model FROM optimizer_shadow s JOIN optimizer_candidates c
        ON s.domain=c.domain AND s.dataset=c.dataset WHERE s.state='scored'
          AND (s.domain LIKE '%/h3/%' OR s.domain LIKE '%/h6/%')
        ORDER BY s.issue LIMIT 600
    """).fetchall()
    if not entries:
        return
    assessor=thermal_governance.existing_assessor()
    for issue in entries:
        actual=recorder.execute("SELECT * FROM observations WHERE id=?", (issue['source_id'],)).fetchone()
        if (not actual or actual['status']!='SCORED' or actual['scenario'] not in thermal_governance.MODES
                or actual['outside_f'] is None or not actual['forecast_source']
                or 'approved V5 thermal correction' in actual['forecast_source']
                or actual['reason']!='verified passive path; measured pack temperature'
                or actual['actual_f']!=issue['actual'] or actual['window_end']!=issue['target']
                or actual['issued_at']!=issue['issue'] or actual['predicted_f']!=issue['baseline']
                or not issue['frozen']<issue['issue']<=issue['issued_at']<issue['target']-600):
            continue
        session=thermal_governance.verified_session(live,actual,thermal_governance.MODES[actual['scenario']],assessor)
        if session is None:
            continue
        band=assessor.temp_band((actual['outside_f']-32)/1.8)
        generation=issue['dataset']
        cohorts[(issue['domain'],actual['forecast_source'],band,generation)].append({
            'forecast_id':issue['source_id'],'frozen_at':issue['frozen'],'issued_at':issue['issue'],
            'learned_at':actual['scored_at'],'target_at':issue['target'],'session_start':session,
            'status':'SCORED','actual_f':actual['actual_f'],'original_f':issue['baseline'],
            'corrected_f':issue['challenger'],'coefficients':issue['model'],'job_id':generation,
            'horizon':int(actual['label'][1:])})


if __name__=='__main__':
    print(json.dumps(export(),indent=2,allow_nan=False))
