# GHOST-QWEN-PROSE-V3.2: allow verified River 3 name; reject unsupported numerals
#!/usr/bin/env python3
"""GHOST Intelligence V3: separate cache of local Qwen briefings based on verified measurements.
Reads production telemetry via existing read-only core. Writes only to the Intelligence data directory.
No model training, remote commands, or changes to GHOST winter computations.
"""
import argparse
import json
import math
import os
from pathlib import Path
import tempfile
import time
import urllib.request

DATA_DIR = Path(os.environ.get('GHOST_INTEL_V3_DIR', '/var/lib/ghost-intelligence'))
CACHE_PATH = DATA_DIR / 'briefing_v3.json'
LLM_API = 'http://127.0.0.1:8895/v1/chat/completions'


def numeric(value):
    if isinstance(value, bool):
        return None
    try:
        n=float(value)
        return n if math.isfinite(n) else None
    except (ValueError, TypeError):
        return None


def value(v, fmt='.1f', unit=''):
    n=numeric(v)
    return f'{n:{fmt}}{unit}' if n is not None else 'not available'


def facts(report,question=None):
    # GHOST-TESSIE-DEEP-V5: local read-only Tessie sensor and comparable-history evidence
    try:
        import tessie_intelligence as _g5
        _deep=_g5.qwen_context(_g5.evaluate(),question)
    except Exception:
        _deep={'observations':[],'historical':[],'current_signals':{},'status':'unavailable'}
    """Evidence is calculated by trusted code, not by the language model."""
    c=report.get('current') or {}
    w=report.get('thermal') or {}
    power=report.get('charging_power') or {}
    trips=report.get('trip_baseline') or {}
    learning=report.get('learning') or {}
    obs=report.get('observations') or []
    hist=report.get('history') or []
    trend='No comparable six-hour journal baseline yet'
    if len(hist)>=2:
        last=hist[-1]
        last_ts=numeric(last.get('ts'))
        last_pack=numeric(last.get('pack_f'))
        if last_ts is not None and last_pack is not None:
            candidates=[h for h in hist if isinstance(h,dict) and numeric(h.get('ts')) is not None and
                        4.5*3600 <= last_ts-numeric(h.get('ts')) <= 7.5*3600 and numeric(h.get('pack_f')) is not None]
            if candidates:
                earlier=min(candidates,key=lambda h:abs(last_ts-numeric(h.get('ts'))-6*3600))
                delta=round(last_pack-numeric(earlier['pack_f']),1)
                hours=round((last_ts-numeric(earlier['ts']))/3600,1)
                trend=f'Pack changed {delta:+.1f}°F over {hours:.1f} observed hours; this alone does not establish cause'
    forecasts=w.get('forecasts') or []
    now=numeric(w.get('right_now_score'))
    departure=numeric(w.get('next_departure_score',w.get('score')))
    if now is None:
        # Never substitute the departure score for a measured Right Now score.
        now_text='not available (do not substitute departure score)'
    else:
        now_text=f'{now:.2f}/100'
    forecast=[]
    for f in forecasts:
        if not isinstance(f,dict): continue
        hours=numeric(f.get('hours'))
        if hours not in (1,3,6):continue
        forecast.append(f'{hours:g}h {value(f.get("pack_f"),unit="°F")}')
    charging=power.get('charging_state') or c.get('charging_state') or 'unknown'
    watts=power.get('input_w')
    if watts is None:
        charge_detail='input watts not established by available telemetry'
    else:
        method=power.get('input_method') or 'unspecified telemetry'
        charge_detail=f'input {round(float(watts))} W by {method}; vehicle telemetry, NOT independent wall meter'
    if power.get('fresh') is False:
        charge_detail += ' (source is stale; not a current power claim)'
    pack=power.get('pack_w')
    if pack is not None:
        charge_detail+=f'; net pack electric flow {round(float(pack)):+d} W (different from input; sign convention may vary)'
    anomalies=[]
    for item in obs[:5]:
        if not isinstance(item,dict):continue
        anomalies.append(f"{str(item.get('severity','info')).upper()}: {str(item.get('title','Observation'))[:65]} — {str(item.get('detail',''))[:200]}")
    return {
        'deep_evidence':_deep,
        'measured_right_now':now_text,
        'projected_departure':f'{departure:.2f}/100' if departure is not None else 'not available',
        'soc':value(c.get('soc'),unit='%'),
        'pack':value(c.get('pack_f'),unit='°F'),
        'outside':value(c.get('outside_f'),unit='°F'),
        'heater':'ON' if c.get('battery_heater_on')==1 else 'OFF' if c.get('battery_heater_on')==0 else 'unknown',
        'cabin_climate':'ON' if c.get('climate_on')==1 else 'OFF' if c.get('climate_on')==0 else 'unknown',
        'tesla_conditioning':'ON' if c.get('preconditioning')==1 else 'OFF' if c.get('preconditioning')==0 else 'unknown',
        'charging':f'{charging}; {charge_detail}',
        'scenario':str(w.get('scenario_kind') or 'unknown'),
        'forecasts':', '.join(forecast) or 'unavailable',
        'retention_samples':int(numeric(w.get('retention_samples')) or 0),
        'range_status':'See the separate calibration progress display; do not discuss calibration in routine narration',
        'recent_drives':int(numeric(trips.get('drive_count')) or 0),
        'drive_median':value(trips.get('median_wh_mile'),fmt='.0f',unit=' Wh/mi'),
        'recent_pack_trend':trend,
        'snapshot_count':int(numeric(learning.get('snapshot_count')) or 0),
        'trip_memory_count':int(numeric(learning.get('trip_memory_count')) or 0),
        'telemetry_age_sec':round(float(numeric(c.get('age_sec')) or 999999)),
        'alerts':anomalies,
        'river3':'RIVER 3 only: ' + str((report.get('river3') or {}).get('status','unmapped')),
        'coverage_note':'Historical learning is retrieval from a separate journal, not language-model weight updates.'
    }


# GHOST-INSIGHT-READABLE-V3.1: natural prose with source-grounded fallback
def deterministic(f):
    """Readable, source-grounded fallback; no claims beyond supplied evidence."""
    import re
    stale=f.get('telemetry_age_sec',999999)>300
    intro=(f"At the time of this briefing, the Tesla had {f['soc']} charge and its battery pack was "
           f"{f['pack']}, compared with {f['outside']} outside. Right Now readiness was "
           f"{f['measured_right_now']}; the separate Next Departure forecast was "
           f"{f['projected_departure']}.")
    if stale:
        intro='The latest Tesla telemetry is older than five minutes, so these readings may no longer be current. '+intro
    charging=f.get('charging','')
    m=re.search(r'input\s+(\d+)\s+W',charging)
    if m and 'stale' not in charging:
        charge_line=f"Tesla-derived charging input was approximately {int(m.group(1)):,} watts."
    elif 'charging;' in charging:
        charge_line='Tesla reported charging, but its input wattage was not established.'
    else:
        charge_line='There was no verified active charging wattage in this observation.'
    heater=f.get('heater','unknown')
    heating=('The direct battery-heater sensor was ON.' if heater=='ON' else
             'The direct battery-heater sensor was OFF.' if heater=='OFF' else
             'The battery-heater state could not be verified.')
    climate=' Cabin climate was active, which does not establish that the battery heater was running.' if f.get('cabin_climate')=='ON' else ''
    middle=charge_line+' '+heating+climate
    trend=f.get('recent_pack_trend') or ''
    context=(f"The outlook is based on the {f.get('scenario','unknown').replace('_',' ')} scenario. "
             '')
    if trend.startswith('Pack changed'):
        context+=' '+trend+'.' if not trend.endswith('.') else ' '+trend
    alerts=f.get('alerts') or []
    if alerts:
        context+=' GHOST flagged '+str(alerts[0]).split(': ',1)[-1].rstrip('.')+'. This is an observation, not a diagnosis.'
    else:
        context+=' No supported alert was reported in this snapshot.'
    return '\n\n'.join((intro,middle,context))


# GHOST-QWEN-NATURAL-V3.3: replace Boolean inventory with verified natural evidence
def qwen(f):
    # GHOST-V66-CHECKED-4B: The language model can only add validated narrative.
    # Unverified commentary is discarded; deterministic(f) remains the fallback.
    import json
    import sys
    import time
    import urllib.request

    if f.get('telemetry_age_sec', 999999) > 180:
        return None, 'stale_telemetry'
    try:
        guard_home=str(Path(__file__).resolve().parent)
        if guard_home not in sys.path:
            sys.path.insert(0,guard_home)
        import engine as guard
        ev=guard.live_evidence()  # independent, source-grounded V5 + verified V6.2 captures
        feedback=guard.score().get('feedback',{})
        style=('precise' if feedback.get('not_helpful',0)>=3 and
               feedback.get('not_helpful',0)>feedback.get('helpful',0) else 'observant')
        start=time.monotonic()
        enhanced=False
        try:
            with urllib.request.urlopen('http://127.0.0.1:8895/health',timeout=3) as response:
                health=json.load(response)
            enhanced=health.get('backend')=='ghost-ai' and health.get('remote_reachable') is True
        except Exception: pass
        retry_reasons = {
            'numerical_claim_not_in_verified_evidence',
            'unsupported_continuous_temperature_trend',
            'unsupported_pack_temperature_decrease',
            'unsupported_pack_temperature_increase',
        }
        for attempt in range(2):
            messages=list(guard.prompt(ev,style))
            messages.append({'role': 'user', 'content': (
                'Interpret the current measurement and the observed operating state. '
                'Treat previous readings as historical snapshots. A pair of pack readings '
                'supports a comparison of those snapshots only. Predictions are future estimates, '
                'and scenarios depend on the stated condition continuing. Do not assert that temperature is unchanged unless the timeframe and matching observations support that claim. If evidence is missing, '
                'use another verified observation. Leave numerical interpretation to the verified readout.'
            )})
            if attempt:
                messages.append({'role':'user','content':(
                    'Use only a verified present operating observation and a relevant uncertainty. '
                    'Omit temperature change entirely, and omit all numbers, predictions, '
                    'rates, ranges, explanations of cause, and claims of vehicle action.'
                )})
            payload={'model':'local','messages':messages,
                     'max_tokens':(180 if enhanced else 105) if not attempt else 80,
                     'temperature':0.18 if not attempt else 0.05,
                     'top_p':0.8,'stream':False,
                     'chat_template_kwargs':{'enable_thinking':False}}
            req=urllib.request.Request(LLM_API,data=json.dumps(payload).encode('utf-8'),
                                       headers={'Content-Type':'application/json'})
            with urllib.request.urlopen(req,timeout=300 if not attempt else 120) as response:
                data=json.load(response)
            text=data['choices'][0]['message'].get('content','')
            if not isinstance(text,str):
                return None,'model_invalid_content'
            text=text.strip()
            if not text:
                return None,'model_empty_content'
            violation=guard.validate(text,ev)
            if not violation:
                print('GHOST: ACCEPTED guarded local Qwen commentary in '+
                      str(round(time.monotonic()-start,1))+'s',flush=True)
                f['inference_backend']=data.get('ghost_backend','unknown')
                f['inference_model']=data.get('model','unknown')
                return text,'local_qwen'
            print('GHOST: REJECTED local Qwen commentary: '+str(violation)+
                  ' (verified fallback retained)',flush=True)
            if attempt or violation not in retry_reasons:
                return None,'v66_guard_'+str(violation)[:100]
    except Exception as exc:
        print('GHOST: local Qwen commentary unavailable: '+type(exc).__name__+
              ' (verified fallback retained)',flush=True)
        return None,'v66_error_'+type(exc).__name__



def read_cache():
    try:
        data=json.loads(CACHE_PATH.read_text())
        if not isinstance(data,dict):raise ValueError('bad cache')
        age=max(0,time.time()-float(data.get('generated_at') or 0))
        data['age_seconds']=round(age)
        data['stale']=age>90*60  # GHOST-V66: hourly 4B commentary; live verified readings refresh separately
        return data
    except (OSError,ValueError,TypeError):
        return {'mode':'awaiting_first_briefing','text':'GHOST is preparing its first local AI briefing. The existing readiness display is unaffected.','stale':True}


def save_cache(data):
    DATA_DIR.mkdir(parents=True,exist_ok=True)
    # Own data directory only. Atomic write and fsync prevent partial JSON responses.
    fd,tmp=tempfile.mkstemp(prefix='.briefing-',suffix='.json',dir=str(DATA_DIR))
    try:
        with os.fdopen(fd,'w',encoding='utf-8') as out:
            json.dump(data,out,ensure_ascii=False,allow_nan=False)
            out.flush();os.fsync(out.fileno())
        os.chmod(tmp,0o640)
        os.replace(tmp,CACHE_PATH)
    finally:
        if os.path.exists(tmp):os.unlink(tmp)


def generate(use_llm=True):
    import intel_core
    report=intel_core.snapshot(include_history=True)
    f=facts(report)
    # GHOST-ADAPTIVE-V4: independent verified readout, no unguarded model prose.
    import adaptive_v4
    try:
        adaptive=adaptive_v4.evaluate(intel_core.GHOST_DB,(report.get('current') or {}).get('sample_ts'))
        adaptive=adaptive_v4.enrich(adaptive,f,report)
    except Exception as exc:
        adaptive={'status':'unavailable','error_type':type(exc).__name__,'findings':[]}
    # GHOST-THERMAL-WATCH-V41: advisory episode history, independent of Qwen.
    try:
        import thermal_watch_v41
        adaptive['thermal_watch']=thermal_watch_v41.update(adaptive,intel_core.GHOST_DB,DATA_DIR/'thermal-watch-v41.json')
    except Exception as exc:
        adaptive['thermal_watch']={'status':'unavailable','error_type':type(exc).__name__}
    # GHOST-BEHAVIOR-WATCH-V43: independent charging and parked investigation memory.
    try:
        import behavior_watch_v43
        adaptive['behavior_watch_v43']=behavior_watch_v43.update(adaptive,intel_core.GHOST_DB,DATA_DIR/'behavior-watch-v43.json')
    except Exception as exc:
        adaptive['behavior_watch_v43']={'status':'unavailable','error_type':type(exc).__name__}
    # GHOST-STRUCTURED-BRIEFING-V44: model ranks typed evidence; prose is rendered by trusted code.
    import briefing_v44
    text, structured, ordered = briefing_v44.render(f,adaptive,use_llm)
    # GHOST-TARGETED-INVESTIGATION-V45
    import investigation_v45
    text, investigation = investigation_v45.augment(text,structured,ordered,f,adaptive,use_llm)
    adaptive['investigation_v45']=investigation
    adaptive['briefing_v44']=structured
    adaptive['findings']=ordered
    adaptive['selection_backend']=structured['selection_backend']
    adaptive['selection_model']=structured['selection_model']
    mode='local_qwen' if structured['selection_backend'] in ('ghost-ai','pi-local') else 'verified_fallback'
    f['inference_backend']=structured['selection_backend']
    f['inference_model']=structured['selection_model']
    print('GHOST Adaptive V4: '+str(adaptive.get('status'))+'; selection='+str(adaptive.get('selection_backend','deterministic')),flush=True)
    payload={'version':3,'generated_at':time.time(),'source_ts':(report.get('current') or {}).get('sample_ts'),
             'mode':'local_qwen' if mode=='local_qwen' else 'verified_fallback',
             'reason':mode,'text':text,'verified':f,'adaptive_v4':adaptive,
             'learning':'GHOST retrieves updated Tesla history; Qwen weights are not automatically modified.'}
    save_cache(payload)
    return payload


def main():
    ap=argparse.ArgumentParser();ap.add_argument('action',choices=['generate','report','test'])
    ap.add_argument('--no-llm',action='store_true')
    args=ap.parse_args()
    if args.action=='test':
        test={'current':{'soc':52,'pack_f':80.1,'outside_f':51,'battery_heater_on':0,'climate_on':1,'preconditioning':1,'age_sec':45},
              'thermal':{'right_now_score':84.19,'next_departure_score':82,'forecasts':[{'hours':1,'pack_f':78}]},
              'charging_power':{'input_w':1500,'input_method':'reported_charge_input_kw','fresh':True,'charging_state':'charging'},
              'trip_baseline':{'drive_count':20},'learning':{'snapshot_count':15},'river3':{'status':'UNMAPPED'}}
        f=facts(test);s=deterministic(f)
        assert f['measured_right_now']=='84.19/100' and f['projected_departure']=='82.00/100'
        assert '1,500' not in f['charging'] or '1500 W' in f['charging']
        assert 'battery-heater sensor was OFF' in s and '84.19' in s
        print('PASS: right-now separation, direct heater, watts evidence, deterministic fallback')
        return
    if args.action=='report':
        print(json.dumps(read_cache(),indent=2,ensure_ascii=False));return
    p=generate(use_llm=not args.no_llm)
    print(f"GHOST V3 briefing: mode={p['mode']} reason={p['reason']} telemetry_age={p['verified']['telemetry_age_sec']}s")
    print(p['text'])

if __name__=='__main__':main()

# Question evidence: facts and historic comparisons are computed here, not by Qwen.
def question_context(question,report,evidence):
    c=facts(report,question)
    wanted=['deep_evidence','measured_right_now','projected_departure','soc','pack','outside','heater','cabin_climate',
            'tesla_conditioning','charging','forecasts','scenario','retention_samples','drive_median',
            'recent_drives','recent_pack_trend','snapshot_count','trip_memory_count','alerts','river3']
    chosen={k:c.get(k) for k in wanted}
    # Deliberately compact for 0.6B Qwen with 2048 context window.
    return 'TRUSTED ANSWER: '+evidence+'\nLIVE AND HISTORIC FACTS: '+json.dumps(chosen,ensure_ascii=False, separators=(',',':'))[:1800]
