"""Bounded read-only investigation plans; model selects a query, code evaluates it."""
import json, math, time
from pathlib import Path
import briefing_v44 as b

QUALITY=Path('/var/lib/ghost-tesla-ai/quality/v2-latest.json')

def number(v):
    return float(v) if isinstance(v,(int,float)) and not isinstance(v,bool) and math.isfinite(v) else None

def count(v):
    return v if isinstance(v,int) and not isinstance(v,bool) and v>=0 else None

def report(path=QUALITY,now=None):
    now=time.time() if now is None else now
    try:
        with path.open('rb') as f: raw=f.read(2_000_001)
        if len(raw)>2_000_000:return None
        d=json.loads(raw)
        if not isinstance(d,dict) or d.get('version')!='2.0.0' or d.get('lookback_days')!=7:return None
        t=number(d.get('generated_epoch'))
        if t is None or not 0<=now-t<=7200 or not isinstance(d.get('models'),dict):return None
        return d
    except (OSError,ValueError,TypeError):return None

def metric(d,name,context):
    try:m=d['models'][name]['7d'][context]
    except (KeyError,TypeError):return None
    if not isinstance(m,dict):return None
    n=count(m.get('forecasts')); e=count(m.get('origin_episodes')); mae=number(m.get('episode_weighted_mae_pp'))
    if n is None or e is None or mae is None or not 0<=mae<=100 or not 0<e<=n:return None
    return mae,e,n

def fmt_metric(label,m):
    if m is None:return label+': no usable score'
    mae,e,n=m
    return f'{label}: {mae:.2f} percentage points episode-weighted MAE ({e} observed origin segments, {n} forecast windows)'+ ('; sparse segment coverage' if e<5 else '')

def coverage(a):
    parts=[]
    for label,x in [('Thermal',a.get('thermal',{})),('Charging',a.get('behavior_v42',{}).get('CHARGE_POWER',{})),('Parked drain',a.get('behavior_v42',{}).get('PARK_DRAIN',{}))]:
        n=count(x.get('windows')); days=count(x.get('days'))
        if x.get('status')=='collecting' and n is not None and days is not None:
            parts.append(f'{label}: {n}/12 windows, {days}/3 UTC days; still needs at least {max(0,12-n)} windows and {max(0,3-days)} additional represented days')
        elif x.get('status') in ('no_comparable_current_window','no_continuous_comparable_current_hour'):parts.append(label+': no eligible current window')
    return ('; '.join(parts)+'. Matching requirements can change with operating conditions; totals are not lifetime training counts.' if parts else 'No collecting detector with a usable coverage count in this snapshot.')

def thermal(a):
    t=a.get('thermal',{}); rate=number(t.get('observed_f_per_hour'))
    x=next((x for x in a.get('snapshot_changes',[]) if x.get('nominal_minutes')==60),{})
    delta=number(x.get('pack_delta_f')); mins=number(x.get('elapsed_minutes'))
    if rate is None or delta is None or mins is None or not 50<=mins<=70:return 'Thermal cross-check lacks an eligible rate or timestamped one-hour endpoint.'
    msg=f'Passive matched-window rate {rate:+.2f}°F/h; separate endpoint change {delta:+.1f}°F over {mins:g} minutes.'
    if rate*delta>0:msg+=' Both indicate the same direction over their respective windows; they can share telemetry and are not independent corroboration.'
    else:msg+=' The two measurements need not cover identical intervals; do not infer a continuous trend or cause.'
    if t.get('status')=='collecting':msg+=' Comparable thermal history is insufficient to classify the rate.'
    return msg

def context_for(f):
    if f.get('scenario')=='charging_passive' and f.get('heater')=='OFF' and f.get('cabin_climate')=='OFF' and f.get('tesla_conditioning')=='OFF':return 'charging'
    # A parked detector with an eligible window establishes applicability separately.
    return None

def forecast(f,a,d):
    if d is None:return 'The session-weighted forecast report is missing, incompatible or older than two hours. Recheck after the next scorer run; no current reliability estimate.'
    ctx=context_for(f)
    if ctx is None and a.get('behavior_v42',{}).get('PARK_DRAIN',{}).get('status') in ('collecting','watch','no_watch_threshold_crossed'):ctx='stationary'
    if ctx is None:return 'No verified current charging or parked context for a specialist comparison. Do not generalize an all-state score to this vehicle state.'
    name='soc_60m' if ctx=='charging' else 'park_soc_180m'
    same=metric(d,name,ctx); trans=metric(d,name,'transition')
    msg=fmt_metric(name+' '+ctx,same)+'; '+fmt_metric(name+' transition',trans)+'. '
    if ctx=='charging':msg+=fmt_metric('charge_soc_60m charging specialist',metric(d,'charge_soc_60m','charging'))+'. '
    return msg+'Seven-day observational scores; groups can overlap in origin segments and models need not share identical forecasts. Not a prediction interval or a promotion decision.'

def plans(f,a):
    opts=[{'id':'BASELINE_AUDIT','severity':'info','text':'Investigate evidence gaps across thermal, charging and parked detectors. '+coverage(a)}]
    if number(a.get('thermal',{}).get('observed_f_per_hour')) is not None:opts.append({'id':'THERMAL_CROSSCHECK','severity':'info','text':'Cross-check passive thermal rate against separately sampled hour endpoints without attributing cause.'})
    opts.append({'id':'FORECAST_CONTEXT','severity':'info','text':'Read the latest session-weighted forecast audit and examine SOC error by current operating context and transitions.'})
    watches={x['id'] for x in b.usable(a) if x['severity']=='watch'}
    if watches:
        opts.insert(0,{'id':'ACTIVE_WATCH','severity':'watch','text':'Investigate the currently reported watch findings, their eligibility and the limits of causal interpretation.'})
    return opts

def run(f,a,use_llm=True,prior_backend=None,path=QUALITY,now=None):
    age=number(f.get('telemetry_age_sec')); ts=number(a.get('source_ts')); now=time.time() if now is None else now
    if a.get('status')!='ok' or age is None or not 0<=age<=180 or ts is None or not 0<=now-ts<=300:
        return {'status':'unavailable','plan':'NONE','backend':'deterministic','model':None,'text':'No fresh adaptive evidence for a targeted investigation.'}
    opts=plans(f,a)
    # Deterministic default: active watch, otherwise useful contextual model audit.
    opts.sort(key=lambda x:0 if x['severity']=='watch' else 1 if x['id']=='FORECAST_CONTEXT' else 2)
    ordered,backend,model=b.select(opts, bool(use_llm and prior_backend=='ghost-ai'))
    key=ordered[0]['id']; d=None
    if key=='FORECAST_CONTEXT':
        d=report(path,now); text=forecast(f,a,d)
    elif key=='THERMAL_CROSSCHECK':text=thermal(a)
    elif key=='BASELINE_AUDIT':text=coverage(a)
    else:
        items=[x for x in b.usable(a) if x['severity']=='watch']
        text=f'{len(items)} watch finding(s) remain prioritized. Check separate eligible windows and episode recovery before closing; coincident deviations do not establish a shared cause.'
    result={'status':'ok','plan':key,'backend':backend,'model':model,'text':text,'source_ts':ts,'quality_report_epoch':d.get('generated_epoch') if d else None}
    print(f'GHOST V4.5 investigation: plan={key} backend={backend} model={model}',flush=True)
    return result

def augment(text,meta,ordered,f,a,use_llm):
    try:r=run(f,a,use_llm,meta.get('selection_backend'))
    except Exception as e:
        r={'status':'unavailable','plan':'NONE','backend':'deterministic','model':None,'text':'Targeted investigation unavailable ('+type(e).__name__+').'}
    section='\n\nTargeted investigation: '+r['text']
    meta['full_text']+=section
    # Never remove original watch findings from the dashboard/voice version.
    if len(text)+len(section)<=2350:text+=section
    elif not any(x['severity']=='watch' for x in ordered):
        head=text.split('\n\nAdditional verified findings:',1)[0]
        if len(head)+len(section)+100<=2350:
            text=head+section+'\n\nAdditional verified findings (full record retained):'
            for x in ordered[1:]:
                if len(text)+len(x['text'])+2<=2300:text+='\n\n'+x['text']
    return text,r
