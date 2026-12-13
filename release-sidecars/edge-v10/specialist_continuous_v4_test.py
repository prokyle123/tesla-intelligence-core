"""Disposable ledger test and numerical certificate on a real qualified panel when available."""
import json,sqlite3,time,math
from collections import Counter
import numpy as np
import specialist_continuous_v4 as v
import edge_campaign as ec
import edge_scheduling as es

SCHEMA='''CREATE TABLE workers(id TEXT PRIMARY KEY,seen REAL,capabilities TEXT);
CREATE TABLE jobs(id TEXT PRIMARY KEY,dataset TEXT,kind TEXT,profile INTEGER,priority INTEGER,state TEXT DEFAULT 'queued',worker TEXT,attempts INTEGER DEFAULT 0,parent TEXT,expires REAL,checkpoint INTEGER DEFAULT 0);
CREATE TABLE edge_studies(id TEXT PRIMARY KEY,scope TEXT,horizon TEXT,created REAL,train_end REAL,cutoff REAL,input_hash TEXT UNIQUE,spec TEXT,calibration TEXT,interval_rows TEXT,physical TEXT);'''

def check_certificate(spec):
    a=np.asarray(spec['rows'],dtype=float); y=a[:,-1]; sol={}
    for k,f in spec['model']['families'].items():
        x=a[:,f['indices']];sol[k]=np.linalg.solve(x.T@x/len(x)+f['ridge']*np.eye(x.shape[1]),x.T@y/len(x)).tolist()
    ec.certify(spec,sol)

def main():
    now=time.time(); d=int(now//v.DAY)-10; cut=d*v.DAY
    scales=[('x',1),('y',1),('z',1)]; cols=v.base.columns(scales)
    rows=[[1.,math.sin(i),math.cos(i),i%7/7,0.,i%3/3,0.,i%5/5,0.,.1*(i%7)] for i in range(48)]
    cal=[[r[:-1],20.,20.+r[-1],d+i%2,20.] for i,r in enumerate(rows[:20])]
    p=dict(id='synthetic',domain='cabin_thermal',units='°C',reference='persistence',columns=cols,feature_scales=scales,
        feature_revision=v.base.FEATURE_REVISION,rows=rows,calibration=cal,train_end=cut-100,origin=cut,cutoff=cut+v.DAY+100,reserve=cut+3*v.DAY,
        preferred='mobile',families={'bias':{'indices':[0],'ridge':.2},'full':{'indices':list(range(len(cols))),'ridge':.4}})
    work=v.candidates([p,p]); assert len(work)>=3 and len({w[0] for w in work})==len(work)
    signatures=[]
    for ident,panel,batch,preferred,spec in work:
        fs=spec['model']['families'];assert 2<=len(fs)<=16
        signatures.extend((tuple(f['indices']),f['ridge']) for f in fs.values());assert spec['model']['specialist_feature_revision']!=v.base.FEATURE_REVISION
        check_certificate(spec)
    assert len(set(signatures))==len(signatures)
    assert v.candidates([dict(p,cutoff=p['reserve'])])==[]
    db=sqlite3.connect(':memory:');db.row_factory=sqlite3.Row;db.executescript(SCHEMA)
    for name,g,tier,power in [('s25-test','mobile',3,'Connected'),('desktop-test','desktop',0,'')]:
        db.execute('INSERT INTO workers VALUES(?,?,?)',(name,now,json.dumps(dict(intelligence_class=g,tier=tier,monitoring={'charging':power}))))
    new,n,left=v.admit(db,work,now);assert new.get('mobile',0)>0 and 'desktop' not in new
    assert es.next_job(db,'s25-test',{'tier':3,'intelligence_class':'mobile'}) is not None
    assert es.next_job(db,'s25-test',{'tier':0,'intelligence_class':'mobile'}) is None
    db.execute("UPDATE workers SET capabilities=? WHERE id='desktop-test'",(json.dumps(dict(intelligence_class='desktop',tier=4)),))
    for _ in range(6):v.admit(db,work,now)
    old=db.execute('SELECT count(*) FROM jobs').fetchone()[0]
    assert old==len(work);assert v.admit(db,work,now)[0]=={}
    db.execute("UPDATE jobs SET state='finished'");assert v.admit(db,work,now)[0]=={}
    print('PASS: actual EDGE scheduler, thermal/tier gate, chronological reserve, independent numerical certificates and permanent deduplication.',flush=True)
    real=v.candidates(v.load_panels(v.base.PANEL,now));assert real,'No qualified current V3 panels; refusing deployment.'
    for spec in [real[0][-1],real[-1][-1]]:check_certificate(spec)
    print('PASS: current real inventory:',len(real),'additional distinct batches,',sum(len(x[-1]['model']['families']) for x in real),'candidate fits; first and last numerical certificates passed.',flush=True)
if __name__=='__main__':main()
