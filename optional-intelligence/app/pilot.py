#!/usr/bin/env python3
"""GHOST V6 read-only live-evidence / 4B personality pilot.

Only the pilot's own SD-card journal and report files are writable. Production
telemetry, Winter readiness, Tessie history and Qwen3 0.6B remain untouched.
"""
import argparse
from datetime import datetime, timezone
import json
import math
import os
from pathlib import Path
import re
import sqlite3
import sys
import time
import urllib.error
import urllib.request

APP=Path(__file__).resolve().parent
HOME=Path('/var/lib/ghost-intelligence/ghost-v6-pilot-results')
API='http://127.0.0.1:8896/v1/chat/completions'


def text_value(x, limit=180):
    return str(x if x is not None else 'unknown').replace('\n',' ')[:limit]


def safe_number(x):
    if isinstance(x,bool):return None
    try:
        v=float(x)
        return v if math.isfinite(v) else None
    except (ValueError,TypeError):return None


def evidence_from_live():
    sys.path.insert(0,str(APP))
    import intel_core
    import briefing_v3
    report=intel_core.snapshot(include_history=True)
    if not isinstance(report,dict):raise RuntimeError('Unexpected Intelligence snapshot shape')
    facts=briefing_v3.facts(report)
    if not isinstance(facts,dict) or 'measured_right_now' not in facts or 'projected_departure' not in facts:
        raise RuntimeError('Installed briefing facts() incompatible with V6 pilot')
    age=safe_number(facts.get('telemetry_age_sec'))
    if age is None or age>300:
        raise RuntimeError(f'Tesla telemetry is stale or age unknown ({age}); refusing a live-sensor briefing')
    historical=facts.get('deep_evidence') or {}
    if not isinstance(historical,dict):historical={}
    comps=[]
    for item in historical.get('historical') or []:
        if isinstance(item,dict) and isinstance(item.get('text'),str):
            comps.append({'category':text_value(item.get('category'),25),'text':text_value(item['text'],360),
                          'narrative':text_value(item.get('narrative',''),170)})
    anomalies=[]
    for item in historical.get('observations') or []:
        if isinstance(item,dict) and item.get('title'):
            anomalies.append({'key':text_value(item.get('key'),48),
                              'severity':text_value(item.get('severity'),14),
                              'title':text_value(item.get('title'),80),
                              'detail':text_value(item.get('detail'),300)})
    # A narrow allowlist; do not retain private vehicle identifiers or raw telemetry.
    keys=('measured_right_now','projected_departure','soc','pack','outside','heater',
          'cabin_climate','tesla_conditioning','charging','recent_pack_trend',
          'scenario','range_status','telemetry_age_sec')
    readings={k:text_value(facts.get(k),240) for k in keys}
    return {'source':'GHOST verified briefing_v3.facts + read-only Tessie V5',
            'readings':readings,'comparisons':comps[:3], 'anomalies':anomalies[:3],
            'historical_evidence_count':len(comps), 'qualifying_anomaly_count':len(anomalies)}


def make_prompt(ev):
    readings=ev['readings']
    lines=['Verified readings (only these are current measurements):']
    descriptions={
        'measured_right_now':'Current Right Now readiness',
        'projected_departure':'Projected next-departure readiness, NOT a current score',
        'soc':'Battery state of charge', 'pack':'Battery pack temperature',
        'outside':'Outside air temperature', 'heater':'DIRECT battery heater sensor',
        'cabin_climate':'Cabin climate', 'tesla_conditioning':'Tesla conditioning signal (NOT battery-heater proof)',
        'charging':'Charging state and vehicle-reported input',
        'recent_pack_trend':'Recent measured pack trend', 'scenario':'Forecast scenario',
        'range_status':'Forecast uncertainty caveat', 'telemetry_age_sec':'Telemetry age in seconds'
    }
    for k in descriptions:lines.append(f'- {descriptions[k]}: {readings.get(k,"unknown")}')
    if ev['comparisons']:
        lines.append('Read-only historical comparisons (not fault diagnoses):')
        for c in ev['comparisons']:lines.append('- '+c['text'])
    else:lines.append('No qualified Tessie historical comparisons supplied. Do not claim that behavior is typical/unusual.')
    if ev['anomalies']:
        lines.append('Qualified sensor observations (not hardware diagnoses):')
        for a in ev['anomalies']:lines.append('- '+a['title']+': '+a['detail'])
    else:lines.append('No qualifying Tessie historical anomalies in supplied evidence; this is not a complete diagnostic check.')
    return '\n'.join(lines)


def fallback_note(ev):
    if ev['anomalies']:
        a=ev['anomalies'][0]
        return f"I flagged a sensor observation: {a['title']}. {a['detail']} The cause has not been established."
    qualified=[c for c in ev['comparisons'] if 'not enough' not in c['text'].lower() and 'not established' not in c['text'].lower()]
    if qualified:
        return 'Here is what the historical evidence shows: '+qualified[0]['text']
    return 'I have the latest verified readings, but not enough comparable history to make a reliable judgment about what is normal under the current conditions.'


def validate_model_note(note, evidence=None):
    if not isinstance(note,str):return 'not_string'
    note=note.strip()
    if not 30<=len(note)<=680:return 'bad_length'
    if re.search(r'\d',note):return 'numbers_must_come_from_verified_renderer'
    if any(x in note.lower() for x in ('ready to leave','safe to drive','guaranteed','definitely caused',
          'must be caused','hardware failure','faulty battery','pack is warming up',
          'heater will','fault code','critical failure','certainly due to')):
        return 'unsupported_conclusion'
    if any(x in note.lower() for x in ('caused by', 'because of', 'definitely due',
          'likely due to', 'points to a failing', 'is a sign of battery damage')):
        return 'unverified_causal_explanation'
    if note.count('\n')>3:return 'too_many_lines'
    if evidence is not None:
        has_comparison=any('not established' not in x.get('text','').lower() and
                           'not enough' not in x.get('text','').lower()
                           for x in evidence.get('comparisons',[]))
        if not has_comparison and not evidence.get('anomalies'):
            comparisons_without_basis=('higher than usual','lower than usual',
                   'faster than normal','slower than normal','compared with previous',
                   'within its normal','outside its normal','historically normal',
                   'better than past','worse than past','something unusual',
                   'unusual pattern','charging is normal','charging is abnormal',
                   'everything is stable','cooling faster','cooling slower')
            if any(x in note.lower() for x in comparisons_without_basis):
                return 'no_comparable_baseline'
    return None


def query_4b(ev):
    system=(
      'You are GHOST: a calm, perceptive, matter-of-fact onboard Tesla monitoring assistant. '
      'Sound natural and occasionally dry-witted, but never flippant during a warning. '
      'Add ONE short spoken-style analytical observation, about two sentences, under 70 words. '
      'Do not recap the numerical readings: a separate verified renderer already speaks those. '
      'Use no digits or numerical quantities in your response. '
      'Only interpret historical comparisons if the provided evidence explicitly supports them. '
      'Never guess faults, causes, battery-heater activity, future charging, or safety to depart. '
      'If the comparisons are insufficient, say so naturally. '
      'Avoid phrases like measured flag is true, data source unavailable, or model predicts. '
      'Do not mention JSON, Qwen, or technical field names. '
      'Do not instruct changes to the car. No greetings or sign-offs. '
      'Do not use the term efficiency unless independently measured efficiency is supplied.'
    )
    payload={'model':'local','messages':[{'role':'system','content':system},
                {'role':'user','content':'Provide only your short GHOST analytical observation from this verified evidence:\n'+make_prompt(ev)}],
             'max_tokens':110,'temperature':0.25,'top_p':0.8,'stream':False,
             'chat_template_kwargs':{'enable_thinking':False}}
    req=urllib.request.Request(API,data=json.dumps(payload).encode(),headers={'Content-Type':'application/json'})
    start=time.monotonic()
    with urllib.request.urlopen(req,timeout=210) as resp:
        if resp.status!=200:raise RuntimeError(f'Qwen3.5 HTTP status {resp.status}')
        output=json.load(resp)
    elapsed=round(time.monotonic()-start,1)
    note=output['choices'][0]['message'].get('content','').strip()
    usage=output.get('usage') or {}
    return note,elapsed,usage.get('completion_tokens')


def verified_readout(ev):
    r=ev['readings']
    charging=text_value(r.get('charging','unknown'),240)
    # The verified measurements are intentionally rendered by trusted code, not rewritten by the model.
    return ('Your Tesla report shows '+charging+'. The battery pack is '+r['pack']+
            ', outside air is '+r['outside']+', and the direct battery heater is '+r['heater']+
            '. Right Now readiness is '+r['measured_right_now']+
            '; projected next-departure readiness is '+r['projected_departure']+
            '. These are different scores; neither is a guarantee of departure safety.')


def save_journal(ev,note,accepted,elapsed,tokens):
    HOME.mkdir(parents=True,exist_ok=True)
    path=HOME/'v6-pilot.sqlite3'
    db=sqlite3.connect(path)
    try:
        db.execute('''CREATE TABLE IF NOT EXISTS observations(
           id INTEGER PRIMARY KEY, ts INTEGER NOT NULL, source_age_sec REAL,
           current_readings TEXT NOT NULL, historical_compared INTEGER NOT NULL,
           anomaly_count INTEGER NOT NULL, generated_commentary TEXT NOT NULL,
           local_model_accepted INTEGER NOT NULL, latency_sec REAL, tokens INTEGER)''')
        db.execute('''INSERT INTO observations(ts,source_age_sec,current_readings,historical_compared,
           anomaly_count,generated_commentary,local_model_accepted,latency_sec,tokens)
           VALUES (?,?,?,?,?,?,?,?,?)''',
           (int(time.time()),safe_number(ev['readings'].get('telemetry_age_sec')),
            json.dumps(ev['readings'],ensure_ascii=False),ev['historical_evidence_count'],
            ev['qualifying_anomaly_count'],note,int(accepted),elapsed,tokens))
        db.execute('DELETE FROM observations WHERE ts < ?',(int(time.time()-90*86400),))
        db.commit()
    finally:db.close()
    return path


def selftest():
    demo={'readings':{'measured_right_now':'82/100','projected_departure':'90/100',
          'soc':'48%','pack':'70°F','outside':'40°F','heater':'OFF',
          'cabin_climate':'OFF','tesla_conditioning':'OFF',
          'charging':'charging; input 1400 W by telemetry',
          'recent_pack_trend':'not available','scenario':'charging_passive',
          'range_status':'not calibrated','telemetry_age_sec':'20'},
          'comparisons':[],'anomalies':[],'historical_evidence_count':0,'qualifying_anomaly_count':0}
    assert validate_model_note('I do not have enough comparable history to call this unusual. The current readings are still available.') is None
    assert validate_model_note('Your readiness is 95 and you are safe to drive.') is not None
    assert validate_model_note('Charging is normal tonight, and everything is stable.',demo)=='no_comparable_baseline'
    assert validate_model_note('I think the battery is cooling because of a faulty component.',demo)=='unverified_causal_explanation'
    assert 'No qualified' in make_prompt(demo)
    assert '82/100' in verified_readout(demo)
    print('SELFTEST PASS: evidence scoping, safe validation, verified output; no Pi files opened or changed')


def main():
    p=argparse.ArgumentParser(description='GHOST V6 isolated Qwen3.5 4B personality pilot')
    p.add_argument('action',choices=['selftest','evidence','run','latest'])
    args=p.parse_args()
    if args.action=='selftest':selftest();return
    if args.action=='latest':
        result=HOME/'latest.json'
        if not result.is_file():raise RuntimeError('No completed pilot results found')
        output=json.loads(result.read_text())
        print(json.dumps(output,indent=2,ensure_ascii=False));return
    ev=evidence_from_live()
    if args.action=='evidence':
        print('GHOST V6 verified evidence (privacy-filtered, no model run):')
        print(json.dumps(ev,indent=2,ensure_ascii=False));return
    note=''
    elapsed=0
    tokens=None
    mode='verified_fallback'
    reason='model_unavailable'
    try:
        raw,elapsed,tokens=query_4b(ev)
        problem=validate_model_note(raw,ev)
        if problem is None:
            note=raw.strip();mode='qwen35_4b_pilot';reason='accepted'
        else:
            reason=problem
    except Exception as exc:
        reason='model_error:'+type(exc).__name__
    if not note:note=fallback_note(ev)
    accepted=(mode=='qwen35_4b_pilot')
    now=datetime.now(timezone.utc).isoformat()
    result={'generated_utc':now,'mode':mode,'reason':reason,'seconds':elapsed,
            'generated_tokens':tokens,'verified_readout':verified_readout(ev),
            'model_commentary':note,'history_comparisons_count':ev['historical_evidence_count'],
            'historical_anomaly_count':ev['qualifying_anomaly_count'],
            'notice':'PILOT ONLY: not sent to dashboard or spoken automatically. Model weights unchanged.'}
    journal=save_journal(ev,note,accepted,elapsed,tokens)
    latest=HOME/'latest.json'
    tmp=HOME/'.latest.tmp'
    tmp.write_text(json.dumps(result,indent=2,ensure_ascii=False))
    os.replace(tmp,latest)
    print('GHOST V6 PERSONALITY PILOT')
    print('\nVERIFIED READOUT:\n'+result['verified_readout'])
    print('\n4B ANALYSIS ('+mode+', '+reason+'):\n'+note)
    print('\nResponse:',elapsed,'seconds,',tokens,'tokens')
    print('Historical matches:',ev['historical_evidence_count'],'qualifying observations:',ev['qualifying_anomaly_count'])
    print('Local pilot journal:',journal)
    print('Results:',latest)
    print('No production model, service, telemetry database, or dashboard edits.')

if __name__=='__main__':
    try:main()
    except Exception as e:
        print('V6 PILOT ERROR:',type(e).__name__,str(e),file=sys.stderr)
        sys.exit(1)
