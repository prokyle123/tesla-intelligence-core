"""Shared EDGE eligibility and lightweight attempt evidence."""

import edge_campaign as campaign
import intelligence_research as intelligence
import v9_replay
import ghost_shared_compute as shared
import live_mobile
import adaptive_research as adaptive

SCHEMA = """
CREATE TABLE IF NOT EXISTS edge_job_attempts(
 job TEXT NOT NULL REFERENCES jobs(id), attempt INTEGER NOT NULL, worker TEXT NOT NULL,
 offered_at REAL NOT NULL, accepted_at REAL, PRIMARY KEY(job,attempt)
);
CREATE INDEX IF NOT EXISTS edge_job_attempts_worker ON edge_job_attempts(worker,offered_at DESC);
"""


def tier_allows(job,tier):
    return tier >= 1 and (job['kind']!='train' or tier>=3 or (tier==2 and job['profile']==0))


def next_job(db, worker, caps, *, include_throttled=False):
    tier = max(caps.get('tier',0),4 if include_throttled else 0)
    if not tier:
        return None
    lanes=live_mobile.capability_lanes(caps)
    background=adaptive.eligible_lanes(caps)
    return db.execute(f"""SELECT j.*, s.spec FROM jobs j LEFT JOIN edge_studies s ON s.id=j.id
        WHERE j.state='queued' AND (coalesce(json_extract(s.spec,'$.model.campaign'),'')<> 'ghost-live-mobile-v1'
          OR (? AND json_extract(s.spec,'$.model.live_mobile.expires_at')>CAST(strftime('%s','now') AS REAL)
          AND json_extract(s.spec,'$.model.live_mobile.lane') IN (?,?,?))) AND (coalesce(json_extract(s.spec,'$.model.campaign'),'') NOT IN ('adaptive-measured-fit-v1','adaptive-measured-search-v1') OR (? AND json_extract(s.spec,'$.model.adaptive_research.lane') IN (?,?,?))) AND NOT EXISTS (SELECT 1 FROM edge_worker_recovery_v1 r WHERE r.job=j.id AND r.worker=? AND r.until_ts>CAST(strftime('%s','now') AS REAL)) AND
        (coalesce(json_extract(s.spec,'$.model.campaign'),'')<>'rtx-development-grid-v1'
          OR ? OR s.created<=CAST(strftime('%s','now') AS REAL)-300) AND
        (CASE WHEN json_extract(s.spec,'$.model.protocol')=? THEN
             (?=json_extract(s.spec,'$.model.worker_class') OR (? IN ('mobile','desktop') AND {shared.SQL}))
         ELSE ? AND ((kind='replay' AND (? OR coalesce(json_extract(s.spec,'$.model.protocol'),'')<>?))
             OR (kind='train' AND ?>=2 AND profile<=?)
             OR (kind='study' AND ? AND (? OR json_extract(s.spec,'$.model.protocol')<>?))) END)
        ORDER BY j.priority DESC, CASE WHEN json_extract(s.spec,'$.model.worker_class')=? THEN 0 ELSE 1 END,j.attempts,j.id LIMIT 1""",
        (bool(lanes), 'cpu' if 'cpu' in lanes else '', 'gpu' if 'gpu' in lanes else '', 'htp' if 'htp' in lanes else '',bool(background), 'cpu' if 'cpu' in background else '', 'gpu' if 'gpu' in background else '', 'htp' if 'htp' in background else '',worker,worker.startswith('rtx-laptop-'),intelligence.POLICY,caps.get('intelligence_class'),caps.get('intelligence_class'),worker!='titan-v10' and not worker.startswith('rtx-laptop-'),
         bool(caps.get('replay_protocol')),v9_replay.PROTOCOL,tier,2 if tier>=3 else 0,
         bool(caps.get('study_protocol')),bool(caps.get('feature_schema')),campaign.PROTOCOL,caps.get('intelligence_class'))).fetchone()


def accept(db,job,now):
    db.execute("""UPDATE edge_job_attempts SET accepted_at=? WHERE job=? AND attempt=? AND accepted_at IS NULL""",
               (now,job['id'],job['attempts']))


def attempt(db,job):
    return db.execute("SELECT offered_at,accepted_at FROM edge_job_attempts WHERE job=? AND attempt=?",
                      (job['id'],job['attempts'])).fetchone()
