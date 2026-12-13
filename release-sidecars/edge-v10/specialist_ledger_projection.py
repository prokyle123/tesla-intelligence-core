#!/usr/bin/env python3
"""Publish an atomic, read-only specialist ledger projection; never mutate EDGE."""
import os, sqlite3, tempfile, time
from contextlib import closing
from pathlib import Path
SOURCE=Path('/var/lib/ghost-research-lab-pi/edge.sqlite3')
TARGET=Path('/var/lib/ghost-tesla-ai/expanded-research/specialist-edge-read.sqlite3')
CAM="CASE WHEN json_valid(s.spec) THEN json_extract(s.spec,'$.model.campaign') END"
PARENT="CASE WHEN json_valid(p.spec) THEN json_extract(p.spec,'$.model.campaign') END"
MATCH=f"({CAM}='specialist-residual-v1' OR ({CAM}='rtx-development-grid-v1' AND {PARENT}='specialist-residual-v1'))"
JOIN=' FROM jobs j LEFT JOIN edge_studies s ON s.id=j.id LEFT JOIN edge_studies p ON p.id=j.parent '
DDL='''
CREATE TABLE workers(id TEXT PRIMARY KEY,seen REAL,capabilities TEXT);
CREATE TABLE jobs(id TEXT PRIMARY KEY,state TEXT,worker TEXT,parent TEXT,receipt TEXT,submitted REAL,expires REAL,result TEXT);
CREATE TABLE edge_studies(id TEXT PRIMARY KEY,scope TEXT,cutoff REAL,spec TEXT,horizon TEXT);
CREATE TABLE projection_meta(created_at REAL NOT NULL);
CREATE INDEX jobs_worker_state ON jobs(worker,state);
CREATE INDEX jobs_state_submitted ON jobs(state,submitted);
'''
def publish(source=SOURCE,target=TARGET):
    start=time.time()
    fd,tmp=tempfile.mkstemp(prefix='.specialist-edge-read-',dir=target.parent)
    os.close(fd)
    try:
        with closing(sqlite3.connect(source.as_uri()+'?mode=ro',uri=True,timeout=8)) as src, closing(sqlite3.connect(tmp,timeout=8)) as dst:
            src.execute('PRAGMA query_only=ON');src.execute('BEGIN')
            dst.execute('PRAGMA journal_mode=DELETE');dst.execute('PRAGMA synchronous=FULL')
            dst.executescript(DDL)
            with dst:
                dst.executemany('INSERT INTO workers VALUES(?,?,?)',src.execute('SELECT id,seen,capabilities FROM workers'))
                dst.executemany('INSERT INTO edge_studies VALUES(?,?,?,?,?)',src.execute("SELECT s.id,s.scope,s.cutoff,json_object('model',json_extract(s.spec,'$.model')),s.horizon"+JOIN+' WHERE '+MATCH))
                # Only specialist receipts and coefficient solutions are copied; unrelated
                # active leases contribute to workload counts, not research evidence.
                dst.executemany('INSERT INTO jobs VALUES(?,?,?,?,?,?,?,?)',src.execute(
                    'SELECT j.id,j.state,j.worker,j.parent,CASE WHEN '+MATCH+' THEN j.receipt END,j.submitted,j.expires,'
                    'CASE WHEN '+MATCH+" AND j.state='finished' AND json_valid(j.result) THEN json_object('solutions',json_extract(j.result,'$.solutions')) END"+JOIN+
                    ' WHERE '+MATCH+" OR j.state IN ('queued','leased')"))
                dst.execute('INSERT INTO projection_meta VALUES(?)',(start,))
            assert dst.execute('PRAGMA quick_check').fetchone()[0]=='ok'
            counts=tuple(dst.execute('SELECT (SELECT count(*) FROM workers),(SELECT count(*) FROM jobs),(SELECT count(*) FROM edge_studies)').fetchone())
        os.chmod(tmp,0o640)
        with open(tmp,'rb') as f:os.fsync(f.fileno())
        # A snapshot is never published in WAL mode and never modified in place.
        os.replace(tmp,target)
        dfd=os.open(target.parent,os.O_RDONLY|os.O_DIRECTORY)
        try:os.fsync(dfd)
        finally:os.close(dfd)
        print('Specialist ledger projection:',counts,'seconds:',round(time.time()-start,2),flush=True)
    finally:
        for suffix in ('','-journal','-wal','-shm'):
            try:os.unlink(tmp+suffix)
            except FileNotFoundError:pass
if __name__=='__main__':publish()
