#!/usr/bin/env python3
"""GHOST V6.2: low-cost verified snapshot journaling. No LLM, no Tesla commands.

Saves sanitized evidence via the installed V6/V6.1 evidence functions into the
existing V6.1 SQLite journal on the Pi microSD card. Does not edit telemetry.
"""
import argparse
import fcntl
import json
from pathlib import Path
import sqlite3
import sys
import tempfile
import time

V61_DIR=Path(__file__).resolve().parent
if str(V61_DIR) not in sys.path:sys.path.insert(0,str(V61_DIR))
import v61

AUTO_MODE='auto_verified_snapshot'
MIN_GAP_S=45*60
MAX_AGE_S=180
LOCK=Path('/var/lib/ghost-intelligence/memory/.v62-collector.lock')

def validate_evidence(ev):
    if not isinstance(ev,dict) or not isinstance(ev.get('readings'),dict):
        raise ValueError('Missing privacy-filtered evidence')
    r=ev['readings']
    age=v61.numeric(r.get('telemetry_age_sec'))
    if age is None or age>MAX_AGE_S or age<0:
        raise ValueError('Telemetry stale or age unknown; not journaling')
    if v61.numeric(r.get('pack')) is None or v61.numeric(r.get('soc')) is None:
        raise ValueError('Required pack/SOC measurements unavailable')
    if not str(r.get('scenario','')).strip():
        raise ValueError('Missing scenario')
    if any(k in r for k in ('vin','latitude','longitude','vehicle_id','token','location')):
        raise ValueError('Unexpected private identifier in evidence')
    return r

def insert_snapshot(ev,db_path=v61.STORE,now=None):
    r=validate_evidence(ev)
    now=int(time.time() if now is None else now)
    db=v61.db_open(db_path)
    try:
        last=db.execute('SELECT created FROM observations WHERE mode=? ORDER BY created DESC LIMIT 1',(AUTO_MODE,)).fetchone()
        if last and now-int(last['created'])<MIN_GAP_S:
            return False,'SKIPPED: an automatic snapshot was already saved within 45 minutes'
        db.execute('''INSERT INTO observations(created,scenario,readings_json,comparisons_json,anomalies_json,commentary,mode,seconds)
          VALUES(?,?,?,?,?,?,?,?)''',(
            now,str(r['scenario'])[:80],json.dumps(r,ensure_ascii=False),
            json.dumps(ev.get('comparisons',[])[:4],ensure_ascii=False),
            json.dumps(ev.get('anomalies',[])[:3],ensure_ascii=False),'',AUTO_MODE,None))
        db.commit()
        return True,('CAPTURED: verified snapshot; scenario='+str(r['scenario'])+
                      ', historical comparisons='+str(len(ev.get('comparisons',[])))+
                      ', qualifying observations='+str(len(ev.get('anomalies',[]))))
    finally:db.close()

def collect():
    LOCK.parent.mkdir(parents=True,exist_ok=True)
    with LOCK.open('a+') as fh:
        try:fcntl.flock(fh,fcntl.LOCK_EX|fcntl.LOCK_NB)
        except BlockingIOError:
            print('SKIPPED: an automatic memory collection is already running');return
        ev=v61.load_base().evidence_from_live()  # uses only privacy-allowlisted readings
        _,message=insert_snapshot(ev)
        print(message)
        print('NOTE: no model was run, retrained, or changed')

def status():
    db=v61.readonly()
    if db is None:print('Memory journal not created');return
    try:
        total=db.execute('SELECT COUNT(*) n FROM observations').fetchone()['n']
        auto=db.execute('SELECT COUNT(*) n,MAX(created) ts FROM observations WHERE mode=?',(AUTO_MODE,)).fetchone()
        generated=db.execute('SELECT COUNT(*) n FROM observations WHERE mode!=?',(AUTO_MODE,)).fetchone()['n']
        print('GHOST V6.2 MEMORY JOURNAL')
        print('Total:',total,'Automatic verified:',auto['n'],'Pilot analyses:',generated)
        print('Latest automatic snapshot:',time.strftime('%Y-%m-%d %H:%M:%S %Z',time.localtime(auto['ts'])) if auto['ts'] else 'none yet')
        print('Stored only on Pi microSD; no model weight training')
    finally:db.close()

def probe():
    ev=v61.load_base().evidence_from_live()
    r=validate_evidence(ev)
    print('LIVE READ-ONLY EVIDENCE: scenario='+str(r.get('scenario'))+
          ', telemetry age='+str(r.get('telemetry_age_sec'))+' seconds'+
          ', historical baselines='+str(len(ev.get('comparisons',[])))+
          ', qualifying findings='+str(len(ev.get('anomalies',[]))))
    print('No data stored by probe')

def selftest():
    fake={'readings':{'scenario':'charging_passive','pack':'70.3°F',
                       'soc':'58%','telemetry_age_sec':'60'},
          'comparisons':[{'category':'charging','text':'Comparable charging input matches history'}],
          'anomalies':[]}
    with tempfile.TemporaryDirectory() as d:
        db=Path(d)/'sample.sqlite3'
        assert insert_snapshot(fake,db,10000)[0]
        assert not insert_snapshot(fake,db,10010)[0]
        assert insert_snapshot(fake,db,10000+3600)[0]
        with sqlite3.connect(db) as c:
            modes=c.execute('SELECT mode,commentary FROM observations ORDER BY created').fetchall()
            assert len(modes)==2 and all(row==(AUTO_MODE,'') for row in modes)
            assert not [r for r in c.execute('SELECT readings_json FROM observations') if 'vin' in r[0]]
        bad=json.loads(json.dumps(fake));bad['readings']['telemetry_age_sec']='999'
        try:insert_snapshot(bad,db,20000);assert False,'Stale accepted'
        except ValueError:pass
    print('SELFTEST PASS: journal append, duplicate protection, stale telemetry rejection, no production reads/writes')

def main():
    p=argparse.ArgumentParser();p.add_argument('command',choices=['selftest','collect','status','probe'])
    a=p.parse_args()
    {'selftest':selftest,'collect':collect,'status':status,'probe':probe}[a.command]()
if __name__=='__main__':
    try:main()
    except Exception as e:
        print('GHOST V6.2 COLLECTOR ERROR:',type(e).__name__,str(e),file=sys.stderr);sys.exit(1)
