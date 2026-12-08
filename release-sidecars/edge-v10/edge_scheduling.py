"""Shared EDGE eligibility and lightweight attempt evidence."""

import edge_campaign as campaign
import intelligence_research as intelligence
import v9_replay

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
    return db.execute("""SELECT j.*, s.spec FROM jobs j LEFT JOIN edge_studies s ON s.id=j.id
        WHERE j.state='queued' AND
        (CASE WHEN json_extract(s.spec,'$.model.protocol')=? THEN
             ?=json_extract(s.spec,'$.model.worker_class')
         ELSE ? AND ((kind='replay' AND (? OR coalesce(json_extract(s.spec,'$.model.protocol'),'')<>?))
             OR (kind='train' AND ?>=2 AND profile<=?)
             OR (kind='study' AND ? AND (? OR json_extract(s.spec,'$.model.protocol')<>?))) END)
        ORDER BY j.priority DESC,j.attempts,j.id LIMIT 1""",
        (intelligence.POLICY,caps.get('intelligence_class'),worker!='titan-v10',
         bool(caps.get('replay_protocol')),v9_replay.PROTOCOL,tier,2 if tier>=3 else 0,
         bool(caps.get('study_protocol')),bool(caps.get('feature_schema')),campaign.PROTOCOL)).fetchone()


def accept(db,job,now):
    db.execute("""UPDATE edge_job_attempts SET accepted_at=? WHERE job=? AND attempt=? AND accepted_at IS NULL""",
               (now,job['id'],job['attempts']))


def attempt(db,job):
    return db.execute("SELECT offered_at,accepted_at FROM edge_job_attempts WHERE job=? AND attempt=?",
                      (job['id'],job['attempts'])).fetchone()
