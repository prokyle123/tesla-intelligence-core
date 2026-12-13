"""Shared development work; never qualifies or promotes a production model."""
import json
from collections import defaultdict

CAMPAIGN = 'genesis-shared-development-v1'
V4 = 'expanded-specialist-features-v4-development'
PROTOCOL = 'intelligence-residual-v1'
# Only the already common specialist wire format, not arbitrary legacy jobs.
SQL = """(json_extract(s.spec,'$.model.protocol')='intelligence-residual-v1'
 AND json_extract(s.spec,'$.model.tier')='A'
 AND json_extract(s.spec,'$.model.purpose')='exploratory'
 AND (json_extract(s.spec,'$.model.campaign')='genesis-shared-development-v1'
 OR (json_extract(s.spec,'$.model.campaign')='specialist-residual-v1'
 AND json_extract(s.spec,'$.model.specialist_feature_revision')='expanded-specialist-features-v4-development')))"""

def shared(model):
    return (model.get('protocol') == PROTOCOL and model.get('tier') == 'A'
            and model.get('purpose') == 'exploratory' and
            (model.get('campaign') == CAMPAIGN or
             (model.get('campaign') == 'specialist-residual-v1' and model.get('specialist_feature_revision') == V4)))

def route(db, job, caps):
    """Called only in the claim writer transaction, before generating the payload hash."""
    if job['kind'] != 'study' or not job['spec']:
        return
    spec = json.loads(job['spec']); model = spec['model']
    group = caps.get('intelligence_class')
    if shared(model) and group in ('mobile','desktop') and group != model.get('worker_class'):
        model['worker_class'] = group
        if db.execute("UPDATE edge_studies SET spec=? WHERE id=? AND EXISTS (SELECT 1 FROM jobs WHERE id=? AND state='queued')",
                      (json.dumps(spec,separators=(',',':'),allow_nan=False),job['id'],job['id'])).rowcount != 1:
            raise RuntimeError('Shared assignment not queued')

def replenish(db, work, now, encode, key, max_bytes):
    """Fixed, bounded sensitivity arms on already qualified V4 development panels."""
    active=[]
    for raw, in db.execute('SELECT capabilities FROM workers WHERE seen BETWEEN ? AND ?', (now-120,now)):
        c=json.loads(raw); group=c.get('intelligence_class'); tier=c.get('tier',0)
        if group in ('mobile','desktop') and type(tier) is int and tier>=1:
            power=str((c.get('monitoring') or {}).get('charging',''))
            active.append((group, 32 if group=='desktop' else (12 if tier>=3 and (power.startswith('Connected') or power in ('Charging','Full')) else 1)))
    if not active: return 0,0
    target=min(96,sum(n for _,n in active))
    pending=db.execute("SELECT count(*) FROM jobs WHERE state IN ('queued','leased')").fetchone()[0]
    today=db.execute("SELECT count(*) FROM edge_studies WHERE created>=? AND json_extract(spec,'$.model.campaign')=?",(now//86400*86400,CAMPAIGN)).fetchone()[0]
    limit=min(24,target-pending,512-today)
    if limit<=0:return 0,0
    # V4 already validated row shape, chronology, source revision and reserves.
    # Pick at most four distinct feature sets per panel, never order by outcomes.
    groups={}; arms=defaultdict(dict)
    for job,p,b,preferred,spec in work:
        k=spec['model']['specialist_v4_training_key']
        groups.setdefault(k,(p,preferred,spec))
        for f in spec['model']['families'].values():
            idx=tuple(f['indices'])
            if len(arms[k])<4: arms[k].setdefault(idx,None)
    counts=dict(db.execute("SELECT scope,count(*) FROM edge_studies WHERE json_extract(spec,'$.model.campaign')=? GROUP BY scope",(CAMPAIGN,)))
    used={}; added=fits=0
    # The new strengths are disjoint from V3, V4, and RTX's declared grids.
    for k in sorted(groups,key=lambda k:(counts.get(groups[k][0]['domain'],0),groups[k][0]['domain'],k)):
        p,preferred,spec=groups[k]
        definitions={f'shared_{i:02d}_{j}':{'indices':list(idx),'ridge':penalty}
                     for i,idx in enumerate(arms[k]) for j,penalty in enumerate((.09,.45,1.50))}
        if len(definitions)<2:continue
        job=key([CAMPAIGN,k,definitions])
        if db.execute('SELECT 1 FROM jobs WHERE id=?',(job,)).fetchone():continue
        # No label data leaves the Pi; calibration remains in edge_studies.
        model=dict(spec['model'],campaign=CAMPAIGN,specialist_feature_revision=CAMPAIGN,
                   families=definitions,worker_class=(preferred if preferred in {g for g,_ in active} else active[0][0]),
                   purpose='exploratory',tier='A',parent=None,
                   question='Fixed ridge sensitivity on a previously admitted chronological development panel; not independent validation.')
        extension=dict(spec,dataset=job,model=model)
        raw=encode(extension)
        if len(raw.encode())>max_bytes:continue
        db.execute("INSERT INTO jobs(id,dataset,kind,profile,priority) VALUES(?,?,'study',0,139)",(job,job))
        db.execute('INSERT INTO edge_studies VALUES(?,?,?,?,?,?,?,?,?,?,?)',
                   (job,p['domain'],spec['horizon'],now,p['train_end'],p['cutoff'],job,raw,encode(p['calibration']),'[]','{}'))
        added+=1; fits+=len(definitions); counts[p['domain']]=counts.get(p['domain'],0)+1
        if added>=limit:break
    return added,fits
