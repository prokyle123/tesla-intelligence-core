"""Adaptive processing of a small, deduplicated advanced thermal search."""

import time

import advanced
import numeric
import numeric_scheduler
import worker

# The first on-host benchmark broke even on a 238-row single fit and favored
# SSH for the 238-row pair of two ridge-bearing configurations.
WEIGHTS = {'ridge-all':1.0, 'ridge-ambient-recent':.75, 'ridge-boost-blend':1.5,
           'boost-shallow':.35, 'boost-recent':.30, 'bagged-stumps':.35}
REMOTE_WORK_MIN = 6000

SCHEMA = """
CREATE TABLE IF NOT EXISTS advanced_trials (
    domain TEXT NOT NULL, dataset TEXT NOT NULL, config TEXT NOT NULL,
    created INTEGER NOT NULL, evidence_end REAL NOT NULL, status TEXT NOT NULL,
    backend TEXT NOT NULL, metrics TEXT, models TEXT, usage TEXT, failure TEXT,
    PRIMARY KEY(domain,dataset,config)
);
"""


def choose(db, source, now, datasets, prefer_remote=False):
    candidates=[]
    for domain, rows in datasets(source, now):
        rows=rows[-600:]
        if len(rows) < 80 or len(advanced.partitions(rows)) < 10:
            continue
        dataset=worker.digest([advanced.VERSION,rows])
        previous = db.execute("SELECT max(evidence_end) FROM advanced_trials WHERE domain=? AND dataset!=?",
                              (domain,dataset)).fetchone()[0]
        if previous and sum(row[0]>previous for row in rows) < 8:
            continue
        tried={row[0] for row in db.execute(
            'SELECT config FROM advanced_trials WHERE domain=? AND dataset=?', (domain,dataset))}
        if len(tried)>=len(advanced.CONFIGS):
            continue
        last=db.execute("SELECT max(created) FROM advanced_trials WHERE domain=?",(domain,)).fetchone()[0]
        errors=db.execute('''SELECT avg(json_extract(metrics,'$.baseline.mae'))
                             FROM jobs WHERE status='done' AND domain=?''',(domain,)).fetchone()[0]
        priority=(min(3.0, errors or 1.0)+.25*(domain.split('/')[1:2] in (['h3'],['h6'])))
        # Keep an aging term so cohorts with usable evidence are eventually investigated.
        wait=min(14, (now-last)/worker.DAY) if last else 1
        candidates.append((-(priority+wait*.2), -len(rows), domain, dataset, rows, tried))
    if not candidates:
        return None
    ordered=sorted(candidates,key=lambda result:result[:3])
    proposals=[]
    for _,_,domain,dataset,rows,tried in ordered:
        choices=configuration_order(db,domain,tried)
        proposal=(domain,dataset,rows,choices)
        proposals.append(proposal)
        if prefer_remote and remote_worthwhile(rows,choices[:2]):
            return proposal
    return proposals[0]


def configuration_order(db,domain,tried):
    coarse=['ridge-all','boost-shallow','bagged-stumps']
    if not tried or len(tried)<2:
        # Pair a regularized fit with a meaningful ensemble alternative.
        coarse=['ridge-all','ridge-boost-blend','boost-shallow','bagged-stumps']
    rankings=[row[0] for row in db.execute("""
        SELECT config FROM advanced_trials WHERE domain=? AND status='done'
        GROUP BY config ORDER BY avg(json_extract(metrics,'$.challenger.mae') -
                                     json_extract(metrics,'$.baseline.mae')),config
    """,(domain,))]
    fine={'ridge-all':'ridge-ambient-recent','boost-shallow':'boost-recent','bagged-stumps':'ridge-boost-blend'}
    choices=list(dict.fromkeys(coarse+[fine[key] for key in rankings if key in fine]+list(advanced.CONFIGS)))
    return [choice for choice in choices if choice not in tried]


def remote_worthwhile(rows, configs):
    samples=sum(len(train) for _,train,_ in advanced.partitions(rows))
    return len(configs)>=2 and samples*sum(WEIGHTS.get(config,0) for config in configs)>=REMOTE_WORK_MIN


def cycle(db, source, now, target, datasets, remote):
    db.executescript(SCHEMA)
    db.executescript(numeric_scheduler.SCHEMA)
    cohorts=[(domain,rows[-600:]) for domain,rows in datasets(source,now)]
    read_datasets=lambda *_: cohorts
    selected=choose(db,source,now,read_datasets,prefer_remote=bool(target))
    retry=db.execute("SELECT value FROM metadata WHERE key='advanced_remote_after'").fetchone()
    numeric_options=[]
    if target:
        for domain,rows in cohorts:
            plan=numeric_scheduler.plan(db,domain,rows,now)
            if plan:
                numeric_options.append((len(plan[1]),domain,rows))
    numeric_options.sort(key=lambda item:(-item[0],item[1]))
    caps=None
    legacy_remote=bool(selected and remote_worthwhile(selected[2],selected[3][:2]))
    if target and (numeric_options or legacy_remote) and (not retry or int(retry[0])<=now):
        try:
            description=remote(target,{'operation':'capabilities'})
            if isinstance(description,dict) and description.get('accepting') is True and (
                    description.get('advanced')==advanced.VERSION or
                    description.get('numeric')==numeric.VERSION):
                caps=description
        except (OSError,ValueError,TypeError,KeyError,AttributeError):
            pass
        if not caps:
            db.execute("INSERT OR REPLACE INTO metadata VALUES('advanced_remote_after',?)",(str(now+1800),))
    if caps and numeric_options:
        attempted=False
        for _,domain,rows in numeric_options:
            status=numeric_scheduler.schedule(db,target,caps,domain,rows,now,remote)
            if status=='done':
                return
            if status=='failed':
                attempted=True
                caps=None
                break
        if not attempted and caps:
            numeric_ready=caps.get('numeric')==numeric.VERSION
            limits=caps.get('numeric_resources')
            if not numeric_ready or not isinstance(limits,dict) or not limits.get('parallel_limit'):
                db.execute("INSERT OR REPLACE INTO metadata VALUES('numeric_after',?)",
                           (str(now+(600 if numeric_ready else 1800)),))
    if not selected:
        return
    domain,dataset,rows,choices=selected
    pair=choices[:2]
    interval=db.execute("SELECT value FROM metadata WHERE key='advanced_local_after'").fetchone()
    if caps and caps.get('advanced')==advanced.VERSION:
        selected_configs=[config for config in pair if config in caps.get('advanced_configs',[])]
        if not remote_worthwhile(rows,selected_configs):
            selected_configs=[]
    else:
        selected_configs=[]
    if selected_configs:
        job={'version':advanced.VERSION,'configs':selected_configs,'rows':rows}
        try:
            found=remote(target,{'operation':'replay-advanced','job':job})
            scores=advanced.score(job,found)
            record(db,domain,dataset,rows[-1][1],now,job,found,scores,'desktop-verified')
            db.execute("INSERT OR REPLACE INTO remote_work VALUES('completed',?,?)",
                       (time.time(),'CPU experiment batch'))
            return
        except (OSError,ValueError,TypeError,KeyError,IndexError,AttributeError,ArithmeticError):
            db.execute("INSERT OR REPLACE INTO metadata VALUES('advanced_remote_after',?)",(str(now+1800),))
    if interval and int(interval[0])>now:
        return
    job={'version':advanced.VERSION,'configs':choices[:1],'rows':rows}
    db.execute("INSERT OR REPLACE INTO metadata VALUES('advanced_local_after',?)",(str(now+7200),))
    try:
        found=advanced.execute(job)
        scores=advanced.score(job,found)
        record(db,domain,dataset,rows[-1][1],now,job,found,scores,'pi')
    except (ValueError,TypeError,KeyError,IndexError,ArithmeticError) as exc:
        db.execute("INSERT OR IGNORE INTO advanced_trials VALUES(?,?,?,?,?,'failed','pi',NULL,NULL,NULL,?)",
                   (domain,dataset,choices[0],now,rows[-1][1],type(exc).__name__))


def record(db,domain,dataset,evidence_end,now,job,result,scores,backend):
    for config, models in result['results']:
        db.execute("INSERT OR IGNORE INTO advanced_trials VALUES(?,?,?,?,?,'done',?,?,?,?,NULL)",
                   (domain,dataset,config,now,evidence_end,backend,
                    worker.canonical(scores[config]).decode(),worker.canonical(models).decode(),
                    worker.canonical(result['usage']).decode()))
        print('advanced thermal',config,backend,'measured MAE',
              round(scores[config]['challenger']['mae'],3),flush=True)
