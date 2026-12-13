"""Bounded supplemental specialist training; uses the existing EDGE protocol and ledger.
All V4 jobs are retrospective development-only, not V3 live-shadow candidates.
"""
import json, math, sqlite3, time, hashlib, os, shutil
from pathlib import Path
from contextlib import closing
from collections import defaultdict, Counter
import specialist_campaign as base
import intelligence_research as intel
import ghost_shared_compute as shared

ROOT=Path('/var/lib/ghost-tesla-ai/expanded-research')
DB=Path('/var/lib/ghost-research-lab-pi/edge.sqlite3')
EXTRA=ROOT/'worker-panels-v4.json'
REV='expanded-specialist-features-v4-development'
CAM=base.CAMPAIGN
DAY=86400
DAILY=4096
PENALTIES=(.075,.15,.30,.60,1.20,1.80)  # disjoint from V3 and existing RTX grid
MAX_PANEL_BYTES=64_000_000
MAX_SPEC_BYTES=700_000  # below installed phone's 768 KiB decompression bound

def finite(x): return type(x) in (int,float) and math.isfinite(x)
def encode(x):return json.dumps(x,separators=(',',':'),allow_nan=False)
def key(x):return hashlib.sha256(encode(x).encode()).hexdigest()

def load_panels(path,now):
    try:
        if path.stat().st_size>MAX_PANEL_BYTES:raise ValueError('inventory exceeds bounded size')
        with path.open() as f:doc=json.load(f)
        if doc.get('version')!=CAM or doc.get('production_approved') is not False or not 0<=now-doc['created_at']<=3*DAY:return []
        return doc['panels']
    except (OSError,ValueError,TypeError,KeyError) as e:
        print('Inventory unavailable:',path.name,type(e).__name__,flush=True);return []

def refresh_extra(now):
    # The V3 split reserves the latest whole UTC days. More data within the
    # same day cannot produce a new chronological development cohort.
    try:
        if EXTRA.stat().st_mtime//DAY>=now//DAY:return
    except OSError:pass
    try:
        mem=int(next(x.split()[1] for x in Path('/proc/meminfo').read_text().splitlines() if x.startswith('MemAvailable:')))*1024
    except (OSError,ValueError,StopIteration):mem=0
    if mem<900*1024**2:
        print('Expanded cohort scan deferred: less than 900 MiB available; using existing V3 panels.',flush=True);return
    import specialist_cohorts_v4 as cohorts
    # Same original measurement qualification and sealed reserve; only extra
    # rolling-origin fractions. The original daily report is never overwritten.
    cohorts.PANEL=EXTRA
    cohorts.prepare(now)

def validated(p):
    try:
        cols=p['columns']; rows=p['rows']; cal=p['calibration']; scales=p['feature_scales']; n=len(cols)
        return (p['feature_revision']==base.FEATURE_REVISION and 1<=n<=32 and len(set(cols))==n
            and cols==base.columns(scales) and 24<=len(rows)<=1024 and 12<=len(cal)<=384
            and p['train_end']<p['origin']<=p['cutoff']<p['reserve']
            and all(len(r)==n+1 and all(finite(v) for v in r) for r in rows)
            and all(len(r)==5 and len(r[0])==n and all(finite(v) for v in r[0]) and all(finite(v) for v in r[1:]) for r in cal)
            and len({r[3] for r in cal})>=2 and all(r[3]*DAY>=p['origin'] and (r[3]+1)*DAY<=p['reserve'] for r in cal))
    except (KeyError,TypeError,ValueError):return False

def arms(p):
    rows=p['rows']; n=len(p['columns'])
    # Exclude unvarying features rather than multiplying identical all-zero fits.
    active={i for i in range(1,n) if any(r[i]!=rows[0][i] for r in rows[1:])}
    temporal=[0]+[i for i in (1,2) if i in active]
    pairs=[tuple(i for i in (j,j+1) if i in active) for j in range(3,n-1,2)]
    pairs=[p for p in pairs if p]
    full=sorted({0,*active}); reference=sorted(set(temporal+list(range(3,min(n,11)))) & {0,*active})
    candidates=[tuple(full),tuple(reference),tuple(temporal)]
    # Controlled feature group ablation and incremental signal studies.
    for pair in pairs:
        candidates.append(tuple(i for i in full if i not in pair))
        candidates.append(tuple(sorted(set(temporal+list(pair)))))
    for a,b in zip(pairs,pairs[1:]):
        candidates.append(tuple(sorted(set(temporal+list(a)+list(b)))))
    return list(dict.fromkeys(x for x in candidates if len(x)>=2))

def candidates(panels):
    seen=set(); result=[]
    for p in sorted(panels,key=lambda p:(p.get('domain',''),p.get('origin',0),p.get('id',''))):
        if not validated(p):continue
        horizon='next' if p['domain'].startswith('tire_') else 'd7' if p['domain']=='battery_aging' else 'm30'
        training_key=key([p['domain'],horizon,p['units'],p['reference'],p['columns'],p['rows']])
        if training_key in seen:continue
        seen.add(training_key)
        definitions=[]
        old={(tuple(f['indices']),float(f['ridge'])) for f in p['families'].values()}
        for idx in arms(p):
            for penalty in PENALTIES:
                if (idx,penalty) in old:continue
                definitions.append(dict(indices=list(idx),ridge=penalty))
        # Additional fixed regularization sensitivity, including removal of two
        # feature groups. No calibration/outcome-driven selection; keep original
        # batch identities exactly as issued. New penalties avoid existing grids.
        active={i for i in range(1,len(p['columns'])) if any(r[i]!=p['rows'][0][i] for r in p['rows'][1:])}
        full=tuple(sorted({0,*active}))
        pairs=[tuple(i for i in (j,j+1) if i in active) for j in range(3,len(p['columns'])-1,2)]
        pairs=[pair for pair in pairs if pair]
        extra_arms=list(arms(p))
        for i,a in enumerate(pairs):
            for b in pairs[i+1:]:
                extra_arms.append(tuple(k for k in full if k not in a and k not in b))
        extra=[]
        seen_fits=old|{(tuple(f['indices']),f['ridge']) for f in definitions}
        for idx in dict.fromkeys(extra_arms):
            if len(idx)<2:continue
            for penalty in (.125,.25,.50,.90,1.25):
                sig=(idx,penalty)
                if sig in seen_fits:continue
                seen_fits.add(sig);extra.append(dict(indices=list(idx),ridge=penalty))
        # Batches contain 2..16 families, compatible with the repaired phone.
        # Stable IDs and names are independent of worker class or scan time.
        batches=[(b,start,definitions[start:start+16],'v4_fit') for b,start in enumerate(range(0,len(definitions),16))]
        batches += [(1000+b,start,extra[start:start+16],'v4_robust') for b,start in enumerate(range(0,len(extra),16))]
        for b,start,fits,prefix in batches:
            if len(fits)<2:continue
            families={f'{prefix}_{start+i:03d}':f for i,f in enumerate(fits)}
            job=key([REV,training_key,families])
            preferred=p['preferred'] if b%2==0 else ('mobile' if p['preferred']=='desktop' else 'desktop')
            model=dict(version='edge-thermal-relu-v1',protocol=intel.POLICY,feature_schema=base.reg.VERSION,
                specialist_feature_revision=REV,specialist_feature_scales=p['feature_scales'],specialist_origin=p['origin'],
                specialist_v4_training_key=training_key,specialist_v4_batch=b,specialist_v4_source_panel=p['id'],
                tier='A',purpose='exploratory',campaign=CAM,columns=p['columns'],families=families,
                domain=p['domain'],source_model=p['domain'],worker_class=preferred,units=p['units'],parent=None,
                reference_baseline=p['reference'],question='V4 predeclared ridge sensitivity and signal ablation; chronological development only, reserved days excluded. Not eligible for V3 live selection.')
            spec=dict(schema='archive-thermal-features-v1',dataset=job,kind='study',scope=p['domain'],horizon=horizon,model=model,rows=p['rows'])
            result.append((job,p,b,preferred,spec))
    return result

def worker_limits(db,now):
    eligible=set();present=set();powered=False;desktops=0
    for raw, in db.execute('SELECT capabilities FROM workers WHERE seen BETWEEN ? AND ?',(now-120,now)):
        try:
            c=json.loads(raw); g=c.get('intelligence_class');tier=c.get('tier',0)
            if g not in ('mobile','desktop'):continue
            present.add(g)
            if type(tier) is not int or tier<1:continue
            eligible.add(g)
            if g=='desktop':desktops+=1
            power=str((c.get('monitoring') or {}).get('charging',''))
            if g=='mobile' and tier>=3 and (power in ('Charging','Full') or power.startswith('Connected')):powered=True
        except (ValueError,TypeError,AttributeError):continue
    return eligible,present,{'mobile':24 if powered else 2,'desktop':96 if desktops>=2 else 64}

def admit(db,work,now):
    # Caller holds the same short SQLite writer transaction as the existing planner.
    # No lease changes, no retry overrides, and no modifications to certified rows.
    eligible,present,limits=worker_limits(db,now)
    counts=Counter(dict(db.execute("""SELECT CASE WHEN json_valid(s.spec) THEN json_extract(s.spec,'$.model.worker_class') END,count(*)
      FROM jobs j JOIN edge_studies s USING(id) WHERE j.state IN ('queued','leased') AND json_valid(s.spec)
      GROUP BY 1""")))
    today=db.execute("""SELECT count(*) FROM edge_studies WHERE created>=? AND json_valid(spec)
      AND CASE WHEN json_valid(spec) THEN json_extract(spec,'$.model.specialist_feature_revision') END=?
      AND CASE WHEN json_valid(spec) THEN json_extract(spec,'$.model.campaign') END=?""",(now//DAY*DAY,REV,CAM)).fetchone()[0]
    remaining=max(0,DAILY-today)
    pending_all=db.execute("SELECT count(*) FROM jobs WHERE state IN ('queued','leased')").fetchone()[0]
    remaining=min(remaining,48,max(0,96-pending_all))
    print('V4 supply budget:',remaining,'admitted today:',today,'global pending:',pending_all,flush=True)
    existing={r[0] for r in db.execute('SELECT id FROM jobs')}
    available=[x for x in work if x[0] not in existing]
    if not available or not remaining or not eligible:
        return {},0,len(available)
    # Rotate domains fairly by their number of admitted V4 studies, then by batch
    # and oldest chronological origin; no ordering by development accuracy.
    domains=Counter(dict(db.execute("""SELECT scope,count(*) FROM edge_studies WHERE json_valid(spec)
       AND CASE WHEN json_valid(spec) THEN json_extract(spec,'$.model.specialist_feature_revision') END=?
       AND CASE WHEN json_valid(spec) THEN json_extract(spec,'$.model.campaign') END=? GROUP BY scope""",(REV,CAM))))
    new=Counter();fits=0
    for group in ('mobile','desktop'):
        if group not in eligible or remaining<=0:continue
        budget=min(32,max(0,limits[group]-counts[group]),remaining)
        while budget:
            options=[x for x in available if x[3]==group or x[3] not in eligible]
            if not options:break
            pick=min(options,key=lambda x:(domains[x[1]['domain']],x[2],x[1]['origin'],x[0]))
            available.remove(pick)
            job,p,b,preferred,original=pick
            if job in existing:continue
            spec=dict(original,model=dict(original['model'],worker_class=group))
            raw=encode(spec)
            if len(raw.encode())>MAX_SPEC_BYTES:continue
            db.execute("INSERT INTO jobs(id,dataset,kind,profile,priority) VALUES(?,?,'study',0,140)",(job,job))
            db.execute('INSERT INTO edge_studies VALUES(?,?,?,?,?,?,?,?,?,?,?)',(job,p['domain'],spec['horizon'],now,p['train_end'],p['cutoff'],job,raw,encode(p['calibration']),'[]','{}'))
            existing.add(job);domains[p['domain']]+=1;new[group]+=1;fits+=len(spec['model']['families']);budget-=1;remaining-=1
    return dict(new),fits,len(available)

def main():
    now=time.time()
    if not DB.is_file():raise RuntimeError('EDGE database missing')
    if shutil.disk_usage(DB.parent).free < 5*1024**3:
        print('V4 admission deferred: less than 5 GiB free on EDGE storage.',flush=True);return
    # Fast supply from the original inventory, even when expanded scan is deferred.
    # Run the expanded scan after admission so existing workers receive work first.
    panels=load_panels(base.PANEL,now)+load_panels(EXTRA,now)
    work=candidates(panels)
    with closing(sqlite3.connect(DB.as_uri()+'?mode=rw',uri=True,timeout=8)) as db,db:
        db.execute('BEGIN IMMEDIATE')
        admitted,fits,left=admit(db,work,now)
        extra=extra_fits=0
        db.execute('SAVEPOINT genesis_shared_refill')
        try:
            extra,extra_fits=shared.replenish(db,work,now,encode,key,MAX_SPEC_BYTES)
        except (ValueError,TypeError,KeyError,sqlite3.Error,OverflowError) as error:
            db.execute('ROLLBACK TO genesis_shared_refill')
            print('Shared development refill deferred:',type(error).__name__,flush=True)
        finally:
            db.execute('RELEASE genesis_shared_refill')
        # Publish supply state atomically with the admission batch.
        db.execute('INSERT OR REPLACE INTO edge_science_state VALUES(?,?)',('v4_supply_status',encode({'at':now,'prepared_batches':len(work),'unadmitted_batches':left,'new_assignments':sum(admitted.values()),'new_shared_assignments':extra,'state':'inventory_exhausted' if work and not left else 'inventory_unavailable' if not work else 'inventory_available'})))
    print('GENESIS shared development assignments:',extra,'distinct candidate fits:',extra_fits,flush=True)
    print('V4 new assignments:',admitted,'candidate fits:',fits,'distinct prepared batches:',len(work),'unadmitted batches:',left,flush=True)
    with closing(sqlite3.connect(DB.as_uri()+'?mode=ro',uri=True,timeout=4)) as db:
        for group,state,count in db.execute("""SELECT CASE WHEN json_valid(s.spec) THEN json_extract(s.spec,'$.model.worker_class') END,j.state,count(*)
            FROM jobs j JOIN edge_studies s USING(id)
            WHERE CASE WHEN json_valid(s.spec) THEN json_extract(s.spec,'$.model.specialist_feature_revision') END=?
            AND CASE WHEN json_valid(s.spec) THEN json_extract(s.spec,'$.model.campaign') END=? GROUP BY 1,2""",(REV,CAM)):
            print('V4 LEDGER:',group,state,count,flush=True)
if __name__=='__main__':
    import sys
    if sys.argv[1:]==['--refresh']:refresh_extra(time.time())
    elif not sys.argv[1:]:main()
    else:raise SystemExit('Unknown argument')
