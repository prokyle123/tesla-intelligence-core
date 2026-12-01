"""Pi-side optional desktop model comparison with a sealed chronological tail."""
import time

import numeric
import worker

SCHEMA="""
CREATE TABLE IF NOT EXISTS numeric_trials (
   domain TEXT NOT NULL, dataset TEXT NOT NULL, config TEXT NOT NULL,
   at INTEGER NOT NULL, holdout_start INTEGER NOT NULL, seed INTEGER NOT NULL,
   metrics TEXT, models TEXT, usage TEXT, failure TEXT,
   PRIMARY KEY(domain,dataset,config)
);
"""


def tuning_data(rows):
    eligible=list(worker.folds(rows))
    if len(eligible)<18:
        return None,None
    cutoff=eligible[-6][0]*worker.DAY
    return [row for row in rows if row[0]<cutoff and row[2]<cutoff], cutoff


def plan(db, domain, rows, now, supported=numeric.CONFIGS):
    cooldown=db.execute("SELECT value FROM metadata WHERE key='numeric_after'").fetchone()
    if cooldown and int(cooldown[0])>now:
        return None
    tuning,cutoff=tuning_data(rows)
    if tuning is None or len(tuning)<85 or len(numeric.partitions(tuning))<7:
        return None
    dataset=worker.digest([numeric.VERSION,tuning])
    latest=db.execute("SELECT max(holdout_start) FROM numeric_trials WHERE domain=? AND dataset!=?",
                      (domain,dataset)).fetchone()[0]
    if latest and sum(row[0]>=latest for row in tuning)<12:
        return None
    trials=db.execute("""SELECT config,json_extract(metrics,'$.challenger.mae')
        FROM numeric_trials WHERE domain=? AND dataset=? ORDER BY 2,config""",(domain,dataset)).fetchall()
    tried={name for name,_ in trials}
    coarse=['robust-all','rf-depth2','boost-depth2','ridge-ambient']
    next_config={'rf-depth2':'rf-depth3','boost-depth2':'boost-recent',
                 'robust-all':'quantile-median','ridge-ambient':'extra-depth2'}
    if not set(coarse).intersection(supported)<=tried:
        candidates=coarse
    else:
        families=[name for name,score in trials if score is not None
                  and next_config.get(name) in supported][:2]
        candidates=[next_config[name] for name in families]
    choices=[name for name in candidates if name not in tried and name in supported][:4]
    if not choices:
        return None
    return dataset,tuning,cutoff,choices


def schedule(db, target, caps, domain, rows, now, remote):
    if not caps or caps.get('numeric')!=numeric.VERSION:
        return None
    memory=caps.get('numeric_resources',{})
    permitted=memory.get('parallel_limit',0) if isinstance(memory,dict) else 0
    if type(permitted) is not int or not 1<=permitted<=4:
        return None
    supported=caps.get('numeric_configs')
    if not isinstance(supported,list):
        return None
    selected=plan(db,domain,rows,now,supported)
    if not selected:
        return None
    dataset,tuning,cutoff,choices=selected
    job={'version':numeric.VERSION,'configs':choices,'rows':tuning,'parallel':min(2,permitted)}
    try:
        numeric.validate(job)
    except (ValueError,TypeError):
        return None
    db.execute("INSERT OR REPLACE INTO metadata VALUES('numeric_after',?)",(str(now+1200),))
    db.commit()

    def acknowledge():
        db.execute("INSERT OR REPLACE INTO remote_work VALUES('accepted',?,?)",
                   (time.time(),'bounded desktop model comparison'))
        db.commit()

    status='done'
    try:
        result=remote(target,{'operation':'replay-numeric','job':job},45,acknowledge)
        scores=numeric.score(job,result)
        for name, models in result['results']:
            db.execute("INSERT OR IGNORE INTO numeric_trials VALUES(?,?,?,?,?,?,?,?,?,NULL)",
                       (domain,dataset,name,now,cutoff,numeric.SEED,worker.canonical(scores[name]).decode(),
                        worker.canonical(models).decode(),worker.canonical(result['usage']).decode()))
        db.execute("INSERT OR REPLACE INTO remote_work VALUES('completed',?,?)",
                   (time.time(),'desktop model comparison'))
        print('desktop numeric tuning batch',len(choices),'configurations',flush=True)
    except (OSError,ValueError,TypeError,KeyError,IndexError,ArithmeticError):
        # A disconnected worker can retry later without turning a transport outage
        # into a failed model family or duplicating evidence.
        db.execute("INSERT OR REPLACE INTO metadata VALUES('numeric_after',?)",(str(now+1800),))
        status='failed'
    finally:
        db.execute("DELETE FROM remote_work WHERE phase='accepted'")
    return status
