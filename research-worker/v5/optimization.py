"""Persistent bounded thermal model search and prospective challenger ledger."""
from contextlib import closing
from dataclasses import dataclass
import json
import sqlite3
import statistics
import time

import worker

VERSION = 'affine-thermal-search-1'
CONFIGS = (
    ('bias', 0, 1, 0),
    ('ambient', 0, 2, 0),
    ('combined', 0, 2, 0),
    ('forecast', 0, 2, 0),
    ('combined', 14, 2, 0),
    ('combined', 28, 2, 0),
    ('combined', 0, 8, 0),
    ('combined', 0, 2, 3),
    ('ambient', 14, 2, 3),
    ('combined', 28, 4, 0, 1.5),
    ('combined', 0, 8, 3, 2.0),
)
SCHEMA = """
CREATE TABLE IF NOT EXISTS optimizer_runs (
    domain TEXT NOT NULL, dataset TEXT NOT NULL, policy TEXT NOT NULL, cutoff INTEGER NOT NULL,
    evidence_end REAL NOT NULL, created INTEGER NOT NULL, trials TEXT NOT NULL,
    winner TEXT NOT NULL, holdout TEXT NOT NULL, status TEXT NOT NULL,
    PRIMARY KEY(domain,dataset)
);
CREATE TABLE IF NOT EXISTS optimizer_candidates (
    domain TEXT PRIMARY KEY, dataset TEXT NOT NULL, frozen INTEGER NOT NULL,
    model TEXT NOT NULL, config TEXT NOT NULL
);
CREATE TABLE IF NOT EXISTS optimizer_shadow (
    source_id INTEGER NOT NULL, dataset TEXT NOT NULL, domain TEXT NOT NULL,
    issue REAL NOT NULL, issued_at INTEGER NOT NULL, target REAL NOT NULL,
    baseline REAL NOT NULL, challenger REAL NOT NULL, state TEXT NOT NULL DEFAULT 'pending',
    actual REAL, PRIMARY KEY(source_id,dataset)
);
"""


@dataclass(frozen=True)
class Split:
    training: list
    tuning: list
    final: list
    cutoff: int


def partition(rows):
    folds = list(worker.folds(rows))
    if len(folds) < 18:
        return None
    end = len(folds)-7
    cutoff = folds[end][0]*worker.DAY
    # Tuning targets and every label used by its fits must mature outside the final period.
    tuning = [(day, train, [r for r in test if r[2]<cutoff]) for day, train, test in folds[:end]]
    tuning = [fold for fold in tuning if fold[2]][-12:]
    final = [row for row in rows if row[0]>=cutoff]
    training = [row for row in rows if row[0]<cutoff and row[2]<cutoff]
    if len(tuning)<9 or len(final)<20:
        return None
    return Split(training,tuning,final,cutoff)


def fit(rows, config):
    method, days, penalty, threshold, *l1 = config
    if days:
        end=max(row[0] for row in rows)
        recent=[row for row in rows if row[0]>=end-days*worker.DAY]
        if len(recent)>=12:
            rows=recent
    samples=[(worker.features(row,method),row[5]-row[3]) for row in rows]
    # Weighted coordinate descent with an optional Huber-like residual update.
    coefficients=[0.,0.,0.]
    weights=[1.]*len(samples)
    for iteration in range(16):
        if threshold and iteration % 4 == 0:
            weights=[min(1,threshold/max(.001,abs(y-sum(a*b for a,b in zip(coefficients,x)))))
                     for x,y in samples]
        for index in range(3):
            denominator=1 if index==0 else penalty
            numerator=0.
            for (x,y),weight in zip(samples,weights):
                estimate=sum(x[j]*coefficients[j] for j in range(3) if j!=index)
                numerator+=weight*x[index]*(y-estimate)
                denominator+=weight*x[index]**2
            if index and l1:
                numerator=max(0,numerator-l1[0]) if numerator>=0 else min(0,numerator+l1[0])
            coefficients[index]=max(-15,min(15,numerator/denominator))
    return coefficients


def predict(row, coefficients):
    vector=worker.features(row,'combined')
    return row[3]+max(-15,min(15,sum(a*b for a,b in zip(coefficients,vector))))


def evaluate(folds, config):
    return statistics.mean(worker.metrics([predict(row,fit_coefficients)-row[5] for row in test])['mae']
                           for fit_coefficients,test in
                           ((fit(train,config),test) for _,train,test in folds))


def summary(rows, model):
    groups={}
    for row in rows:
        groups.setdefault(int(row[0]//worker.DAY),[]).append(predict(row,model)-row[5])
    results=[worker.metrics(errors) for errors in groups.values()]
    return {name:statistics.mean(item[name] for item in results) for name in ('mae','rmse','bias')}


def search(rows, split, prior=None):
    # Previous winners/near neighbors run first, with diversity across families.
    configs=list(CONFIGS)
    if prior in configs:
        configs.remove(prior)
        configs.insert(0,prior)
    coarse=[(evaluate(split.tuning[:4],config),config) for config in configs]
    nominees=sorted(coarse,key=lambda result:result[0])[:3]
    if prior in configs and all(config!=prior for _,config in nominees):
        nominees.append(next(pair for pair in coarse if pair[1]==prior))
    finalists=[(evaluate(split.tuning,config),config) for _,config in nominees]
    score,winner=min(finalists,key=lambda result:result[0])
    model=fit(split.training,winner)
    # Seal the selection before examining one final holdout. Competitors use
    # the same training and test periods as the winner.
    holdout={'windows':len(split.final),
             'days':len({int(row[0]//worker.DAY) for row in split.final}),
             'candidate':summary(split.final,model),
             'champion':summary(split.final,[0.,0.,0.]),
             'bias_only':summary(split.final,fit(split.training,('bias',0,1,0))),
             'portable_combined':summary(split.final,fit(split.training,('combined',0,2,0)))}
    rejected=holdout['candidate']['mae']>=.95*min(
        entry['mae'] for key,entry in holdout.items() if isinstance(entry,dict) and key!='candidate')
    rejected=rejected or abs(holdout['candidate']['bias'])>1.5
    return dict(coarse=coarse,finalists=finalists),winner,holdout,not rejected,model


def cycle(db, datasets, now):
    db.executescript(SCHEMA)
    prior_run=db.execute('SELECT max(created) FROM optimizer_runs').fetchone()[0]
    if prior_run and now-prior_run<3600:
        return
    opportunities=[]
    for domain,rows in datasets:
        if len(rows)<80 or '/coldest12/' in domain:
            continue
        data=worker.digest([VERSION,rows])
        split=partition(rows)
        if split is None:
            continue
        previous=db.execute('''SELECT evidence_end,winner,created FROM optimizer_runs WHERE domain=?
                               ORDER BY created DESC LIMIT 1''',(domain,)).fetchone()
        if previous and (split.cutoff<=previous[0] or sum(row[0]>previous[0] for row in split.final)<20):
            continue
        # Use only pre-holdout champion evidence for priority.
        support=summary(split.training,[0.,0.,0.])
        relevance=1.2 if '/h3/' in domain or '/h6/' in domain else 1
        priority=relevance*(support['mae']+min(2,abs(support['bias'])))
        opportunities.append((priority,domain,data,rows,split,previous))
    if not opportunities:
        return
    _,domain,data,rows,split,previous=max(opportunities,key=lambda item:item[0])
    if db.execute('SELECT 1 FROM optimizer_runs WHERE domain=? AND dataset=?',(domain,data)).fetchone():
        return
    prior=tuple(json.loads(previous[1])) if previous else None
    trials,winner,holdout,passed,model=search(rows,split,prior)
    state='shadow-eligible' if passed else 'rejected-holdout'
    db.execute('INSERT INTO optimizer_runs VALUES (?,?,?,?,?,?,?,?,?,?)',
               (domain,data,VERSION,split.cutoff,max(row[2] for row in split.final),now,
                worker.canonical(trials).decode(),worker.canonical(winner).decode(),
                worker.canonical(holdout).decode(),state))
    if passed:
        db.execute('INSERT OR IGNORE INTO optimizer_candidates VALUES (?,?,?,?,?)',
                   (domain,data,now,worker.canonical(model).decode(),worker.canonical(winner).decode()))
    print('thermal-optimizer',domain.split('/')[1],state,
          round(holdout['candidate']['mae'],3),flush=True)


def prospective(db, recorder, now):
    candidates={row[0]:row[1:] for row in db.execute(
        'SELECT domain,dataset,frozen,model FROM optimizer_candidates')}
    if not candidates:
        return
    with closing(sqlite3.connect(recorder.as_uri()+'?mode=ro',uri=True,timeout=2)) as source:
        for key,scenario,label,car,issue,target,baseline,ambient,source_name in source.execute("""
            SELECT id,scenario,label,car_id,issued_at,window_end,predicted_f,outside_f,forecast_source
            FROM observations WHERE status='PENDING' AND issued_at<=?
               AND min(window_end-600,target_ts)>? AND outside_f IS NOT NULL
            ORDER BY issued_at,id LIMIT 1000""",(now,now)):
            domain=f'{scenario}/{label}/{worker.digest(car)[:12]}'
            if domain not in candidates or 'approved V5 thermal correction' in (source_name or ''):
                continue
            data,frozen,model=candidates[domain]
            if issue<=frozen or not all(type(x) in (float,int) and -100<=x<=200 for x in (baseline,ambient)):
                continue
            latest=db.execute('SELECT max(target) FROM optimizer_shadow WHERE dataset=? AND domain=?',
                              (data,domain)).fetchone()[0]
            if latest is not None and issue<=latest+worker.OBSERVATION_MARGIN:
                continue
            if time.time()>=target-600:
                continue
            challenger=predict((issue,target,None,baseline,ambient,None),json.loads(model))
            db.execute("""INSERT OR IGNORE INTO optimizer_shadow
                (source_id,dataset,domain,issue,issued_at,target,baseline,challenger)
                VALUES (?,?,?,?,?,?,?,?)""",(key,data,domain,issue,int(time.time()),target,baseline,challenger))
        for key,data,target in db.execute("""SELECT source_id,dataset,target FROM optimizer_shadow
                        WHERE state='pending' AND target<=? ORDER BY target LIMIT 64""",(now,)).fetchall():
            measured=source.execute('SELECT status,actual_f,reason,scored_at FROM observations WHERE id=?',
                                    (key,)).fetchone()
            if not measured or measured[0]=='PENDING':
                if target<now-7*worker.DAY:
                    db.execute("UPDATE optimizer_shadow SET state='expired' WHERE source_id=? AND dataset=?",(key,data))
                continue
            valid=(measured[0]=='SCORED' and measured[2]=='verified passive path; measured pack temperature'
                   and type(measured[3]) in (int,float) and measured[3]<=now and type(measured[1]) in (float,int) and -100<=measured[1]<=200)
            db.execute('UPDATE optimizer_shadow SET state=?,actual=? WHERE source_id=? AND dataset=?',
                       ('scored' if valid else 'excluded',measured[1] if valid else None,key,data))
