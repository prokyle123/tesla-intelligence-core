"""Visit-blocked mobile nonlinear trials on measured within-visit windows."""
from bisect import bisect_left
from collections import defaultdict
from itertools import product
import json

import numpy as np

from ghost_tesla_ai.research_lab import archive
import edge_campaign as campaign

POLICY = 'measured-trajectory-residual-v1'
MIN_GAIN = .08
HOUR = 3600
MAX_ROWS = 768


def windows(visits, reserved, hours=1):
    grouped = defaultdict(list)
    for visit in visits:
        rows = visit['rows']
        day = int(rows[0][0]//archive.DAY)
        if reserved.intersection(range(day,int(rows[-1][0]//archive.DAY)+1)):
            continue
        times = [row[0] for row in rows]
        next_issue = times[0]
        for issue,pack,ambient,power in rows:
            if issue < next_issue:
                continue
            next_issue = issue + 240
            i = bisect_left(times,issue+hours*HOUR)
            if i < len(rows) and times[i] <= issue+hours*HOUR+150:
                grouped[day].append([issue,times[i],pack,ambient,power,rows[i][1]])
    return grouped


def balanced(groups, days):
    quota = min(MAX_ROWS//len(days),min(len(groups[day]) for day in days))
    return [groups[day][i*len(groups[day])//quota] for day in days for i in range(quota)]


def trailing_features(visits, issues):
    """Summarize only measured temperatures and power already present at issue."""
    features={}
    for visit in visits:
        rows=visit['rows']
        start=0
        for end,(stamp,pack,ambient,_power) in enumerate(rows):
            while start < end and rows[start+1][0]<=stamp-900:
                start+=1
            if stamp not in issues or stamp-rows[start][0]<900 or stamp-rows[start][0]>1200:
                continue
            prior,prior_pack,prior_ambient,_=rows[start]
            span=(stamp-prior)/3600
            average_power=sum(r[3] for r in rows[start:end+1])/(end-start+1)
            features[stamp]={'charge_input':average_power/2,
                             'pack_slope':(pack-prior_pack)/span/20,
                             'ambient_slope':(ambient-prior_ambient)/span/20}
    return features


def history_panel(rows, days, evidence):
    width=len(rows)//days
    groups={i:[row for row in rows[i*width:(i+1)*width] if row[0] in evidence] for i in range(days)}
    return balanced(groups,range(days)) if min(map(len,groups.values()))>=5 else []


def ridge_errors(train, test):
    a, b = np.asarray(train), np.asarray(test)
    inputs = np.column_stack((np.ones(len(a)),a[:,:3]))
    expected = a[:,4]-a[:,3]
    out = np.column_stack((np.ones(len(b)),b[:,:3]))
    coeff = np.linalg.solve(inputs.T@inputs/len(a)+.2*np.eye(4),inputs.T@expected/len(a))
    return b[:,4]-b[:,3]-out@coeff


def grouped_comparison(block_count, neural_errors, linear_errors):
    """Exact paired development resampling over whole evaluation days."""
    differences=[abs(reference)-abs(candidate)
                 for candidate,reference in zip(neural_errors,linear_errors,strict=True)]
    # The assignment stores equal-sized, contiguous blocks in visit-start
    # order. Later issue timestamps may cross midnight inside a visit.
    gains=np.asarray(differences).reshape(block_count,-1).mean(axis=1).tolist()
    distribution=[sum(sample)/len(gains) for sample in product(gains,repeat=len(gains))]
    return {'paired_visit_days':len(gains),'day_balanced_mae_improvement_f':float(np.mean(gains)),
            'development_bootstrap_90_f':np.quantile(distribution,[.05,.95]).tolist(),
            'interpretation':'Resampling variability over visit-start days in the development panel'}


def reference(rows, model, initial):
    inputs = np.column_stack((np.asarray(rows)[:,:3],np.ones(len(rows))))
    rows = np.asarray(rows)
    expected = rows[:,4]-rows[:,3]
    w = np.array(initial)
    rate, penalty = model['learning_rate'],model['regularization']
    for _ in range(model['epochs']):
        hidden = np.maximum(0,inputs@w[:24].reshape(6,4).T)
        derivative = np.clip(w[-1]+hidden@w[24:30]-expected,-2,2)
        gradient = np.empty(31)
        gradient[:24] = (((derivative[:,None]*w[24:30])*(hidden>0)).T@inputs).ravel()/len(rows)
        gradient[24:30] = hidden.T@derivative/len(rows)
        gradient[:30] += penalty*w[:30]
        gradient[-1] = derivative.mean()
        w -= rate*gradient
    return w.tolist()


def interaction_job(db, dataset, train, test, baseline, now, version, wire, science, day_counts, hours=1,
                    failure=None, history_visits=None):
    """Test compact issue-time interactions while the phone is power limited."""
    design='observed-thermal-history' if history_visits is not None else 'compact-interaction'
    key=science.digest([POLICY,dataset,design])
    if db.execute('SELECT 1 FROM jobs WHERE id=?',(key,)).fetchone():
        return 0
    train_days,test_days=day_counts
    history={}
    if history_visits is not None:
        history=trailing_features(history_visits,{r[0] for r in train+test})
        train,test=history_panel(train,train_days,history),history_panel(test,test_days,history)
        if not train or not test:
            return 0
        baseline=archive.fit(train,True,horizon=hours)
    rows_per_day=len(train)//train_days
    quota=min(rows_per_day,96//train_days)
    training=[train[d*rows_per_day+i*rows_per_day//quota] for d in range(train_days) for i in range(quota)]
    families={'control':{'indices':[0,1,2,3],'ridge':.2}}
    bases={'transfer':[0,1,2,3,4], 'heat':[0,1,2,3,5], 'hinge':[0,1,2,3,6,7]}
    if history:
        trend=[campaign.INDEX[key] for key in ('charge_input','pack_slope','ambient_slope')]
        bases={'history':[0,1,2,3,*trend], 'heat_history':[0,1,2,3,5,*trend],
               'temperature_history':[0,1,2,3,*trend[1:]]}
    families.update({f'{label}_{strength}':{'indices':columns,'ridge':penalty}
                     for label,columns in bases.items()
                     for strength,penalty in (('low',.08),('mid',.25),('high',1.0))})

    def convert(row):
        f=science.row_features(row,baseline,hours,adaptive=True)
        return f[:8]+[history.get(row[0],{}).get(name) for name in campaign.EXTRA],f[8],f[9]

    inputs=[[*v,y-b] for v,b,y in map(convert,training)]
    block_size=len(test)//test_days
    evaluation=[[*convert(row),index//block_size] for index,row in enumerate(test)]
    model={'version':version,'tier':'A','purpose':'exploratory','policy':POLICY,
           'protocol':campaign.PROTOCOL,'feature_schema':campaign.registry.VERSION,
           'columns':campaign.COLS,'families':families,'campaign':'dense-interaction',
           'question':('Do observed pre-issue pack and ambient trends improve long-horizon replay?'
                       if history else 'Can compact issue-time interactions improve on the linear control when neural gains are weak?'),
           'design':design,'train_days':train_days,'evaluation_days':test_days,'failure_evidence':failure,
           'evidence_contract':'preceding-measured-trajectory' if history else 'measured-trajectory'}
    label=f'h{hours}'
    spec={'schema':wire,'dataset':dataset,'kind':'study','scope':'level1','horizon':label,'model':model,'rows':inputs}
    db.execute("INSERT INTO jobs(id,dataset,kind,profile,priority) VALUES(?,?,'study',0,?)",(key,dataset,157 if failure else 144))
    db.execute('INSERT INTO edge_studies VALUES(?,?,?,?,?,?,?,?,?,?,?)',
               (key,'level1',label,now,max(r[1] for r in training),max(r[1] for r in test),key,
                science.encode(spec),science.encode(evaluation),'[]',science.encode(baseline)))
    db.execute('INSERT INTO edge_development_inputs VALUES(?,?,?)',(key,science.encode(training),science.encode(test)))
    return 1


def plan(db, root, reserved, now, version, wire, science, hours=1, failure=None, diagnostics=None):
    if not root:
        return 0
    try:
        seed = json.loads((root/'discovery-v7.json').read_text(encoding='utf-8-sig'))
        if seed['policy'] != 'eki-trajectory-development-v1':
            return 0
        visits = seed['visits']
        all_days = sorted({int(v['rows'][0][0]//archive.DAY) for v in visits})
        # Keep at least the original late evaluation block untouched.
        cutoff = all_days[-max(3,len(all_days)//4)]*archive.DAY
        grouped = windows([v for v in visits if v['rows'][-1][0]<cutoff],reserved,hours)
        days = sorted(grouped)
    except (OSError,ValueError,KeyError,IndexError,TypeError):
        return 0
    if diagnostics is not None:
        diagnostics.update(development_visit_days=len(days),minimum_visit_days=10,
                           possible_origins=len(range(6,len(days)-3,4)))
    if len(days)<(11 if hours==1 else 10):
        return 0
    label=f'h{hours}'
    starts = (('first',240,.018,.025),('second',240,.018,.025))
    for origin in range(6,len(days)-3,4):
        test_days = days[origin:origin+4]
        train_days = days[:origin]
        train, test = balanced(grouped,train_days),balanced(grouped,test_days)
        if max(row[1] for row in train)>=min(row[0] for row in test):
            continue
        baseline = archive.fit(train,True,horizon=hours)
        def features(rows):
            return [[(p-a)/40,w/2,(p-50)/40,archive.predict(row,baseline['rate'],baseline['heat'],horizon=hours)+baseline['residual'],y]
                    for row in rows for _,_,p,a,w,y in (row,)]
        a,b = features(train),features(test)
        dataset = science.digest([POLICY,train,test] if hours==1 else [POLICY,label,train,test])
        if failure and interaction_job(db,dataset,train,test,baseline,now,version,wire,science,
                                       (len(train_days),len(test_days)),hours,failure):
            return 1
        previous = db.execute("""SELECT j.state,j.receipt FROM jobs j JOIN edge_studies s USING(id)
            WHERE j.dataset=? AND j.kind='train' AND json_extract(s.spec,'$.model.policy')=? ORDER BY j.id""",
            (dataset,POLICY)).fetchall()
        active = any(row[0] in ('queued','leased') for row in previous)
        designs = list(starts)
        receipts = [json.loads(row[1]) for row in previous if row[1]]
        if len(receipts)>=2:
            # One follow-up on the development panel. Improvement supports a
            # longer optimization; a tie/loss tests stronger shrinkage instead.
            best = min(receipts,key=lambda r:r['metrics']['calibration']['candidate']['mae_f'])
            improvement = best['matched_ridge']['mae_f']-best['metrics']['calibration']['candidate']['mae_f']
            correction=db.execute('SELECT value FROM edge_science_state WHERE key=?',
                                  ('dense_block_review:'+best['job'],)).fetchone()
            paired=json.loads(correction[0])['corrected'] if correction else best.get('paired_days',{})
            block_floor=paired.get('development_bootstrap_90_f',[0])[0]
            if min(improvement,block_floor)>=MIN_GAIN:
                designs.append(('refinement',400,.012,.012))
            else:
                designs.append(('shrinkage',240,.018,.12))
                added=interaction_job(db,dataset,train,test,baseline,now,version,wire,science,
                                      (len(train_days),len(test_days)),hours,failure)
                if added:
                    return added
        for name,epochs,rate,penalty in designs:
            key = science.digest([POLICY,dataset,name,epochs,rate,penalty])
            if db.execute('SELECT 1 FROM jobs WHERE id=?',(key,)).fetchone():
                continue
            model = {'version':version,'width':6,'epochs':epochs,'learning_rate':rate,'regularization':penalty,
                     'seed':int(key[:7],16),'tier':'A','purpose':'exploratory','policy':POLICY,
                     'campaign':'dense-trajectory-neural','parent':None,'design':name,
                     'train_days':len(train_days),'evaluation_days':len(test_days),
                     'question':'Does robust nonlinear fitting improve on ridge across later measured charging visits?',
                     'failure_evidence':failure}
            spec = {'schema':wire,'dataset':dataset,'kind':'train','scope':'level1','horizon':label,'model':model,'rows':a}
            db.execute("INSERT INTO jobs(id,dataset,kind,profile,priority) VALUES(?,?,'train',0,?)",(key,dataset,158 if failure else 146))
            db.execute('INSERT INTO edge_studies VALUES(?,?,?,?,?,?,?,?,?,?,?)',
                       (key,'level1',label,now,max(r[1] for r in train),max(r[1] for r in test),key,science.encode(spec),
                        science.encode(b),'[]',science.encode(baseline)))
            db.execute('INSERT INTO edge_development_inputs VALUES(?,?,?)',(key,science.encode(train),science.encode(test)))
            return 1
        if active:
            return 0
        if failure and len(receipts)>=2:
            followup=interaction_job(db,dataset,train,test,baseline,now,version,wire,science,
                                     (len(train_days),len(test_days)),hours,failure,visits)
            if followup:
                return followup
    return 0
