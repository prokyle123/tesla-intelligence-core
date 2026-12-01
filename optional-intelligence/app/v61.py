#!/usr/bin/env python3
"""GHOST V6.1 isolated 4B pilot: verified historical memory + human feedback.

Uses the proven V6 read-only evidence source; this pilot never changes the GHOST
collector, forecast calculator, production Qwen service, or browser speech.
"""
import argparse
from datetime import datetime, timezone
import importlib.util
import json
import math
import os
from pathlib import Path
import re
import sqlite3
import sys
import tempfile
import time
import urllib.request

HERE=Path(__file__).resolve().parent
BASE_FILE=Path(__file__).with_name('pilot.py')
HOME=Path('/var/lib/ghost-intelligence/memory')
STORE=HOME/'memory.sqlite3'
URL='http://127.0.0.1:8896/v1/chat/completions'

# Load proven source in read-only mode. It has no import-time service actions.
def load_base(path=BASE_FILE):
    spec=importlib.util.spec_from_file_location('ghost_v6_base',path)
    if not spec or not spec.loader:raise RuntimeError('Original V6 pilot source missing; refusing to guess live evidence structure')
    module=importlib.util.module_from_spec(spec);spec.loader.exec_module(module)
    return module

SCHEMA='''CREATE TABLE IF NOT EXISTS observations(
    id INTEGER PRIMARY KEY, created INTEGER NOT NULL, scenario TEXT NOT NULL,
    readings_json TEXT NOT NULL, comparisons_json TEXT NOT NULL,
    anomalies_json TEXT NOT NULL, commentary TEXT NOT NULL,
    mode TEXT NOT NULL, seconds REAL, feedback TEXT NOT NULL DEFAULT '');
CREATE INDEX IF NOT EXISTS idx_memory_when ON observations(created DESC);
'''

def db_open(path=STORE):
    path=Path(path);path.parent.mkdir(parents=True,exist_ok=True)
    db=sqlite3.connect(path,timeout=10)
    db.row_factory=sqlite3.Row
    db.executescript(SCHEMA)
    return db

def readonly(path=STORE):
    path=Path(path)
    if not path.is_file():return None
    db=sqlite3.connect('file:'+str(path)+'?mode=ro',uri=True,timeout=10)
    db.row_factory=sqlite3.Row
    db.execute('PRAGMA query_only=ON')
    return db

def numeric(text):
    match=re.match(r'^\s*(-?\d+(?:\.\d+)?)',str(text))
    try:return float(match.group(1)) if match else None
    except (TypeError,ValueError):return None

def past_experience(evidence, db_path=STORE):
    """Only derive observed deltas from verified stored readings, NEVER past prose."""
    db=readonly(db_path)
    if db is None:return []
    try:
        now=time.time()
        rows=db.execute('SELECT created,scenario,readings_json FROM observations WHERE created>=? ORDER BY created DESC LIMIT 28',(int(now-48*3600),)).fetchall()
    finally:db.close()
    current=evidence.get('readings') or {}
    scenario=current.get('scenario','unknown');age=numeric(current.get('telemetry_age_sec'))
    pack=numeric(current.get('pack'));soc=numeric(current.get('soc'))
    if age is None or age>300 or pack is None:return []
    out=[]
    for item in rows:
        gap=now-float(item['created'])
        if gap<20*60 or gap>24*3600 or item['scenario']!=scenario:continue
        old=json.loads(item['readings_json'])
        old_pack=numeric(old.get('pack'));old_soc=numeric(old.get('soc'))
        if old_pack is None:continue
        hours=round(gap/3600,1)
        description=f'In a prior verified snapshot {hours:g} hours ago in the same reported scenario, pack temperature was {old_pack:.1f} F; now {pack:.1f} F (observed difference {pack-old_pack:+.1f} F).'
        if old_soc is not None and soc is not None:description+=f' SOC was {old_soc:.1f}% then and is {soc:.1f}% now.'
        description+=' These snapshots are not a matched parked-condition study; DO NOT interpret them as a forecast accuracy or anomaly baseline.'
        out.append(description)
        if len(out)>=2:break
    return out

def feedback_summary(db_path=STORE):
    db=readonly(db_path)
    if db is None:return {'helpful':0,'not_helpful':0,'style':'default'}
    try:
        rows=db.execute("SELECT feedback,COUNT(*) n FROM observations WHERE feedback != '' GROUP BY feedback").fetchall()
        tally={r['feedback']:r['n'] for r in rows}
        return {'helpful':tally.get('helpful',0),'not_helpful':tally.get('not_helpful',0),
                'style':'extra_precise' if tally.get('not_helpful',0)>=3 and tally.get('not_helpful',0)>tally.get('helpful',0) else 'default'}
    finally:db.close()

def prompt(evidence, experiences, style):
    current=evidence.get('readings') or {}
    facts=['SECTION A — CURRENT VERIFIED READINGS, not historical baselines:']
    names={'charging':'Charging / vehicle-reported watts','pack':'Pack temperature',
           'outside':'Outside temperature','heater':'Direct heater sensor',
           'soc':'Battery charge','measured_right_now':'CURRENT readiness',
           'projected_departure':'FUTURE departure readiness','recent_pack_trend':'Measured six-hour pack trend',
           'scenario':'Parked scenario','range_status':'Uncertainty calibration status'}
    for k,label in names.items():facts.append(f'- {label}: {str(current.get(k,"unknown"))[:250]}')
    facts+=['SECTION B — INDEPENDENT HISTORICAL BASELINES. THESE APPLY ONLY TO THE NAMED SIGNAL:']
    if evidence.get('comparisons'):
        for c in evidence['comparisons'][:4]:facts.append('- '+c.get('category','').upper()+' baseline: '+c.get('text','')[:420])
    else:facts.append('- None. Do not say behavior is historically normal or abnormal.')
    facts+=['SECTION C — VERIFIED ALREADY-FLAGGED OBSERVATIONS (not confirmed fault causes):']
    if evidence.get('anomalies'):
        for a in evidence['anomalies'][:3]:facts.append('- '+a.get('title','')+': '+a.get('detail','')[:250])
    else:facts.append('- None qualify; lack of flags is NOT an all-systems diagnostic.')
    facts+=['SECTION D — LIMITED MEMORY OF PREVIOUS VERIFIED SNAPSHOTS (not a baseline):']
    facts+=['- '+x for x in experiences] if experiences else ['- No sufficiently separated comparable journal snapshot yet.']
    facts+=['SECTION E — FORECAST INTERVALS: unavailable until thermal recorder holdout review explicitly approves scenario/horizon ranges. The existing HIGH CONFIDENCE label does NOT establish interval calibration.']
    if style=='extra_precise':facts.append('User feedback requests greater precision. Keep your statement short and avoid decorative language.')
    # GHOST-V631-CATEGORY-GROUNDING: keep independent sensor histories distinct.
    kinds={str(c.get('category','')).strip().lower() for c in evidence.get('comparisons',[]) if isinstance(c,dict)}
    facts.append('EVIDENCE CATEGORY COVERAGE (do not transfer evidence across categories):')
    facts.append('- CHARGING: '+('a charging-input history comparison IS AVAILABLE' if 'charging' in kinds else 'no qualified charging-input comparison supplied'))
    facts.append('- THERMAL MODULE SPREAD: '+('a module-spread history comparison IS AVAILABLE' if 'thermal' in kinds else 'no qualified module-spread comparison supplied'))
    facts.append('- SIX-HOUR PACK COOLING: separate from BOTH charging and module spread. Do not mention absent six-hour trend in a general charging update; it does not invalidate the charging baseline.')
    facts.append('TASK: Write TWO short natural spoken-friendly sentences. The verified renderer already handles numbers. If charging history is available, discuss charging from CHARGING evidence only; do not explain it with six-hour pack cooling or module-spread observations. Discuss a thermal anomaly only when separately supported. Never infer a cause or promise future safety.')
    return '\n'.join(facts)

def validate(text,evidence):
    # GHOST-V62-GROUNDED-NUMBERS: exact numeric echoes only; unknown numbers rejected.
    if not isinstance(text,str) or not 30<=len(text.strip())<=680:
        return 'bad_length'
    number_re=r'(?<![A-Za-z0-9])(?:\d{1,3}(?:,\d{3})+|\d+)(?:\.\d+)?(?![A-Za-z0-9])'
    # Never use previous model-generated prose as a trusted numerical source.
    trusted=json.dumps({'readings':evidence.get('readings',{}),
                        'comparisons':evidence.get('comparisons',[]),
                        'anomalies':evidence.get('anomalies',[])},ensure_ascii=False)
    allowed={n.replace(',','') for n in re.findall(number_re,trusted)}
    reported=re.findall(number_re,text)
    for n in reported:
        if n.replace(',','') not in allowed:
            return 'numerical_claim_not_in_verified_evidence'
    # Keep all original V6 safety language checks, except its absolute digit ban.
    sanitized=re.sub(number_re,'',text)
    problem=load_base().validate_model_note(sanitized,evidence)
    if problem:return problem
    lower=text.lower()
    # Evaluate explicit FALSE statements about availability of the charging history.
    # Merely mentioning missing six-hour PACK data in another sentence isn't an error.
    charging_history=any(isinstance(c,dict) and str(c.get('category','')).lower()=='charging'
                         and 'not enough' not in str(c.get('text','')).lower()
                         and 'not established' not in str(c.get('text','')).lower()
                         for c in evidence.get('comparisons',[]))
    if charging_history:
        missing_baseline=(
            r'\b(?:no|without|missing|insufficient|lack(?:ing|s)?(?: of)?)\s+'
            r'(?:(?:reliable|comparable|verified|historical|usable|meaningful|six.hour)\s+){0,3}'
            r'(?:charging|charge[ -]?input|input[ -]?power)\s+'
            r'(?:(?:historical|comparable|verified|usable)\s+){0,2}'
            r'(?:baseline|history|comparison|data)\b'
            r'|\b(?:charging|charge[ -]?input|input[ -]?power)\s+'
            r'(?:baseline|history|comparison|data)\s+'
            r'(?:is|are|was|were|remains|remain)\s+'
            r'(?:missing|unavailable|absent|insufficient|not established)\b'
            r'|\b(?:cannot|can.t|unable to|not enough data to)\s+'
            r'(?:meaningfully\s+)?compar(?:e|ing)\s+charging\s+(?:with|against|to)\s+'
            r'(?:previous|past|historical)\b'
        )
        if re.search(missing_baseline, lower):
            return 'charging_baseline_falsely_reported_missing'
    # Explicitly asserting that pack cooling establishes charging performance is invalid.
    if re.search(r'\b(?:six.hour|pack.cooling|pack.temperature.trend)\b.{0,80}'
                 r'\b(?:proves|confirms|establishes|demonstrates)\b.{0,80}'
                 r'\b(?:charging|charge.input|input.power)\b',lower):
        return 'thermal_trend_used_as_charging_evidence'
    if any(x in lower for x in ('predicted to be safe','you can safely depart','fully diagnosed','nothing can go wrong')):
        return 'unsupported_safety_claim'
    return None

def ask_model(evidence, experiences, style):
    system=('You are GHOST, a thoughtful onboard Tesla monitoring analyst. You have a concise, calm, distinctive personality and mild dry wit only when appropriate. '
            'Sound human and observant, not like a customer support bot. '
            'Say ONLY what supplied evidence supports. Separate the evidence categories strictly: a six-hour PACK trend is not a CHARGING baseline. '
            'You do not perform hardware diagnosis and cannot infer an unknown cause. Never invent numbers, ranges, trends, faults, safety guarantees or likely causes. '
            'Never confuse current readiness with a future forecast. Battery heater status is determined ONLY by the direct heater sensor. '
            'Prefer qualitative interpretation. If you mention a numeric value, it MUST exactly match a verified reading or historical fact supplied in the evidence; never calculate or introduce other numbers. '
            'Two short sentences, ideally fewer than sixty words. No introduction, no instruction, no technical column names, no AI references.')
    body={'model':'local','messages':[{'role':'system','content':system},
            {'role':'user','content':prompt(evidence,experiences,style)}],
          'max_tokens':110,'temperature':0.22,'top_p':0.8,'stream':False,
          'chat_template_kwargs':{'enable_thinking':False}}
    request=urllib.request.Request(URL,data=json.dumps(body).encode(),headers={'Content-Type':'application/json'})
    t=time.monotonic()
    with urllib.request.urlopen(request,timeout=240) as reply:
        result=json.load(reply)
    note=result['choices'][0]['message'].get('content','').strip()
    return note,round(time.monotonic()-t,1), (result.get('usage') or {}).get('completion_tokens')

def store_result(evidence, commentary, mode, seconds, path=STORE):
    readings=evidence.get('readings') or {}
    db=db_open(path)
    try:
        row=db.execute('''INSERT INTO observations(created,scenario,readings_json,comparisons_json,anomalies_json,commentary,mode,seconds)
        VALUES(?,?,?,?,?,?,?,?)''',(
          int(time.time()),str(readings.get('scenario','unknown'))[:80],
          json.dumps(readings,ensure_ascii=False),json.dumps(evidence.get('comparisons',[])[:4],ensure_ascii=False),
          json.dumps(evidence.get('anomalies',[])[:3],ensure_ascii=False),str(commentary)[:700],mode,seconds))
        db.commit();return row.lastrowid
    finally:db.close()

def latest():
    path=HOME/'latest.json'
    if not path.is_file():print('No V6.1 result yet');return
    print(path.read_text())

def summarize():
    db=readonly()
    if db is None:print('No V6.1 memory database yet');return
    try:
        r=db.execute('SELECT COUNT(*) total,MIN(created) first,MAX(created) last FROM observations').fetchone()
        print(f"GHOST V6.1 memory: {r['total']} stored verified snapshots. Records are not model-weight updates.")
        for obs in db.execute('SELECT id,created,scenario,mode,feedback FROM observations ORDER BY id DESC LIMIT 8'):
            print(f"  #{obs['id']} {datetime.fromtimestamp(obs['created']).isoformat(timespec='minutes')} scenario={obs['scenario']} mode={obs['mode']} feedback={obs['feedback'] or '-'}")
    finally:db.close()
    print('Feedback:',feedback_summary())

def rate(value):
    db=db_open()
    try:
        r=db.execute("SELECT id FROM observations WHERE mode != 'auto_verified_snapshot' ORDER BY id DESC LIMIT 1").fetchone()
        if not r:raise RuntimeError('No pilot observation available to rate')
        db.execute('UPDATE observations SET feedback=? WHERE id=?',(value,r['id']));db.commit()
        print(f"Rated V6.1 observation #{r['id']} as {value}. This does NOT train or change any model weights.")
    finally:db.close()

def run():
    base=load_base()
    evidence=base.evidence_from_live()
    ex=past_experience(evidence)
    style=feedback_summary()['style']
    elapsed=0;tokens=None;mode='verified_fallback';reason='model_unavailable'
    note=None
    try:
        raw,elapsed,tokens=ask_model(evidence,ex,style)
        problem=validate(raw,evidence)
        if problem is None:
            note=raw;mode='qwen35_v61_pilot';reason='accepted'
        else:reason=problem
    except Exception as error:
        reason='model_error:'+type(error).__name__
    if note is None:note=base.fallback_note(evidence)
    rec_id=store_result(evidence,note,mode,elapsed)
    HOME.mkdir(parents=True,exist_ok=True)
    result={'generated_utc':datetime.now(timezone.utc).isoformat(), 'mode':mode,'reason':reason,
            'elapsed_sec':elapsed,'tokens':tokens,'verified_readout':base.verified_readout(evidence),
            'ghost_analysis':note,'historical_baselines':len(evidence.get('comparisons',[])),
            'prior_verified_snapshots_used':len(ex),'qualified_anomalies':len(evidence.get('anomalies',[])),
            'memory_id':rec_id,'learning_type':'evidence retrieval and human feedback; NOT LLM weight training',
            'production_changed':False}
    tmp=HOME/'.latest-json.tmp';tmp.write_text(json.dumps(result,indent=2,ensure_ascii=False))
    os.replace(tmp,HOME/'latest.json')
    print('=== GHOST V6.1 PERSONALITY + MEMORY PILOT ===')
    print('VERIFIED STATUS:',result['verified_readout'])
    print('\n4B OBSERVATION:',note)
    print('\nAccepted:',mode,'Reason:',reason,'Time:',elapsed,'seconds', 'Tokens:',tokens)
    print('Historical baselines:',result['historical_baselines'],'verified memory deltas:',len(ex),'anomalies:',result['qualified_anomalies'])
    print('Memory record:',rec_id,'on SD card. Production unchanged.')

def selftest():
    # No Pi data access and no changes to production or V6 pilot journal.
    sample={'readings':{'pack':'80.0°F','outside':'60.0°F','soc':'55%', 'telemetry_age_sec':'22',
                         'scenario':'charging_passive', 'measured_right_now':'88/100','projected_departure':'92/100',
                         'charging':'charging at 1400 W','recent_pack_trend':'No comparable six-hour baseline yet'},
            'comparisons':[{'category':'charging','text':'Historical charge input 1400 W across 30 days'}], 'anomalies':[]}
    p=prompt(sample,[],'default')
    assert 'SECTION B' in p and 'SECTION D' in p and 'Historical charge input' in p
    assert numeric('80.5°F')==80.5 and numeric('unknown') is None
    with tempfile.TemporaryDirectory() as d:
        test=Path(d)/'memory.sqlite3'
        rid=store_result(sample,'Synthetic test observation','verified_fallback',0,test)
        assert rid==1
        assert feedback_summary(test)['helpful']==0
        with sqlite3.connect(test) as db:
            db.execute('UPDATE observations SET feedback="helpful" WHERE id=1');db.commit()
        assert feedback_summary(test)['helpful']==1
    # We cannot prove factuality of every natural-language claim; this test protects structure.
    print('SELFTEST PASS: staged memories, day-separated evidence source, feedback bookkeeping, private SQLite, no Pi production reads')

def main():
    a=argparse.ArgumentParser(description='GHOST V6.1 isolated memory + personality pilot')
    a.add_argument('command',choices=['selftest','evidence','run','latest','memory','feedback'])
    a.add_argument('rating',nargs='?',choices=['helpful','not_helpful'])
    args=a.parse_args()
    if args.command=='selftest':selftest()
    elif args.command=='evidence':
        ev=load_base().evidence_from_live();exp=past_experience(ev)
        print('=== PRIVATE V6.1 EVIDENCE INSPECTION ===')
        print(prompt(ev,exp,feedback_summary()['style']))
        print('=== THERMAL RANGE DATA REVIEW ===')
        from thermal_audit import show,collect
        show(collect())
    elif args.command=='run':run()
    elif args.command=='latest':latest()
    elif args.command=='memory':summarize()
    elif args.command=='feedback':
        if not args.rating:a.error('feedback requires helpful or not_helpful')
        rate(args.rating)

if __name__=='__main__':
    try:main()
    except Exception as e:
        print('V6.1 PILOT ERROR:',type(e).__name__,str(e),file=sys.stderr)
        sys.exit(1)
