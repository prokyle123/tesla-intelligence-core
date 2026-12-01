"""Apply the existing thermal shadow assessor to V5 prospective records."""
from contextlib import closing
import importlib.util
import json
import math
from pathlib import Path
import sqlite3

import worker

ASSESSOR = Path('/opt/ghost-tesla-ai/release-sidecars/thermal_live_shadow.py')
PRIMARY = Path('/var/lib/ghost-tesla-ai/ghost_ai.sqlite3')
MODES = {'charging_passive': 'parked_charging_passive',
         'charge_complete_passive': 'parked_charge_complete_passive',
         'unplugged_passive': 'parked_conditional',
         'stopped_passive': 'parked_stopped_passive'}
SCHEMA = """
CREATE TABLE IF NOT EXISTS governed_thermal (
  forecast_id INTEGER PRIMARY KEY, domain TEXT NOT NULL, issued_at REAL NOT NULL,
  target_at REAL NOT NULL, frozen_at INTEGER NOT NULL, mode TEXT NOT NULL,
  source TEXT NOT NULL, band TEXT NOT NULL, horizon INTEGER NOT NULL,
  original_f REAL NOT NULL, corrected_f REAL NOT NULL,
  corrected_low_f REAL, corrected_high_f REAL, status TEXT NOT NULL DEFAULT 'PENDING',
  session_start REAL, actual_f REAL, learned_at INTEGER
);
CREATE TABLE IF NOT EXISTS governed_thermal_reviews (
  domain TEXT NOT NULL, source TEXT NOT NULL, band TEXT NOT NULL,
  assessed INTEGER NOT NULL, report TEXT NOT NULL,
  PRIMARY KEY(domain,source,band)
);
"""


def existing_assessor():
    spec = importlib.util.spec_from_file_location('ghost_existing_thermal_assessor', ASSESSOR)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def interval(history, issued, assessor):
    windows = list(assessor.nonoverlap(history))
    days = {int(row['issued_at']//worker.DAY) for row in windows}
    if len(windows) < assessor.MIN_WINDOWS or len(days) < assessor.MIN_DAYS:
        return None
    errors = sorted(abs(row['corrected_f']-row['actual_f']) for row in windows
                    if row['target_at'] < issued)
    if len(errors) < assessor.MIN_WINDOWS:
        return None
    return errors[min(len(errors)-1, math.ceil(.9*(len(errors)+1))-1)]


def verified_session(live, row, mode, assessor):
    first,last=[live.execute("""
        SELECT ts,battery_temp_c FROM telemetry WHERE car_id=? AND source='tessie_api'
        AND battery_temp_c IS NOT NULL AND ts BETWEEN ? AND ?
        ORDER BY abs(ts-?),ts LIMIT 1
    """,(row['car_id'],stamp-600,stamp+600,stamp)).fetchone()
                for stamp in (row['issued_at'],row['window_end'])]
    if not first or not last or last['ts']<=first['ts'] or abs(last['battery_temp_c']*1.8+32-row['actual_f'])>.001:
        return None
    forecast=dict(car_id=row['car_id'],mode=mode,observed_at=first['ts'],actual_at=last['ts'])
    if assessor.interval_valid(live,forecast):
        return assessor.session_start(live,forecast)



def cycle(state, recorder, now, primary=PRIMARY):
    # Call after the shadow transaction commits, so the original collection
    # survives a read failure anywhere in the stricter qualification path.
    with closing(sqlite3.connect(state, timeout=2)) as side, side:
        side.execute("PRAGMA max_page_count=16384")
        side.row_factory = sqlite3.Row
        side.executescript(SCHEMA)
        fresh = side.execute("""
            SELECT i.*,m.frozen_at FROM shadow_issues i JOIN shadow_models m USING(domain)
            WHERE i.issue>=? AND i.issued_by_shadow_at<i.window_end-600
              AND i.issued_by_shadow_at<=? AND NOT EXISTS (
                SELECT 1 FROM governed_thermal g WHERE g.forecast_id=i.source_id)
            ORDER BY i.issue LIMIT 64
        """, (now-30*worker.DAY, now)).fetchall()
        pending = side.execute("""SELECT * FROM governed_thermal WHERE status='PENDING'
                                  AND target_at<? ORDER BY target_at LIMIT 64""", (now,)).fetchall()
        if not (fresh or pending):
            return
        assessor = existing_assessor()
        with closing(sqlite3.connect(recorder.as_uri()+'?mode=ro',uri=True,timeout=2)) as prior, \
                closing(sqlite3.connect(primary.as_uri()+'?mode=ro',uri=True,timeout=2)) as live:
            live.row_factory = prior.row_factory = sqlite3.Row
            for issue in fresh:
                row = prior.execute("""
                    SELECT scenario,label,outside_f,forecast_source FROM observations WHERE id=?
                """, (issue['source_id'],)).fetchone()
                if (not row or row['scenario'] not in MODES or row['label'] not in ('h1','h3','h6')
                        or row['outside_f'] is None or 'approved V5 thermal correction' in (row['forecast_source'] or '')):
                    continue
                band = assessor.temp_band((row['outside_f']-32)/1.8)
                history = side.execute("""
                    SELECT * FROM governed_thermal WHERE domain=? AND source=? AND band=?
                    AND status='SCORED' AND learned_at < ? ORDER BY issued_at
                """, (issue['domain'],row['forecast_source'],band,issue['issued_by_shadow_at']))
                width = interval(history, issue['issued_by_shadow_at'], assessor)
                point = issue['challenger']
                side.execute("""INSERT OR IGNORE INTO governed_thermal
                    (forecast_id,domain,issued_at,target_at,frozen_at,mode,source,band,horizon,
                     original_f,corrected_f,corrected_low_f,corrected_high_f)
                    VALUES(?,?,?,?,?,?,?,?,?,?,?,?,?)""", (
                    issue['source_id'],issue['domain'],issue['issue'],issue['window_end'],
                    issue['frozen_at'], MODES[row['scenario']],row['forecast_source'],band,
                    int(row['label'][1:]),issue['baseline'],point,
                    point-width if width is not None else None,point+width if width is not None else None))
            for issue in pending:
                row = prior.execute("""SELECT * FROM observations WHERE id=?""",
                                    (issue['forecast_id'],)).fetchone()
                if row and row['status']=='PENDING':
                    continue
                scored = row and row['status']=='SCORED' and row['actual_f'] is not None
                session = verified_session(live,row,issue['mode'],assessor) if scored else None
                side.execute("""UPDATE governed_thermal SET status=?,session_start=?,actual_f=?,learned_at=?
                                WHERE forecast_id=?""", (
                    'SCORED' if session is not None else 'EXCLUDED', session,
                    row['actual_f'] if session is not None else None,now,issue['forecast_id']))
            groups = side.execute('SELECT DISTINCT domain,source,band FROM governed_thermal').fetchall()
            for domain, source, band in groups:
                rows = side.execute('SELECT * FROM governed_thermal WHERE domain=? AND source=? AND band=?',
                                    (domain, source, band)).fetchall()
                review = assessor.assess([dict(row, car_id=domain.rsplit('/',1)[-1]) for row in rows])
                if rows[0]['horizon'] not in (3, 6):
                    review['state'] = 'outside_existing_thermal_governor_horizon'
                review['verified_point_outcomes'] = sum(row['status']=='SCORED' for row in rows)
                side.execute('INSERT OR REPLACE INTO governed_thermal_reviews VALUES (?,?,?,?,?)',
                             (domain,source,band,now,json.dumps(review,allow_nan=False)))
