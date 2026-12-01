"""Read-only adaptive briefing evidence. No vehicle actions or forecast changes."""
import json, math, sqlite3, statistics, time, urllib.request
from pathlib import Path
from datetime import datetime, timezone

FIELDS='ts, battery_temp_c, outside_temp_c, shift_state, speed_kmh, charging_state, climate_on, preconditioning, battery_heater_on, charge_input_kw, battery_level'

def num(x):
    try:
        x=float(x)
        return x if math.isfinite(x) else None
    except (ValueError,TypeError): return None

def mode(r):
    if r['shift_state']!='P' or num(r['speed_kmh']) is None or abs(num(r['speed_kmh']))>=2: return None
    if any(r[k]!=0 for k in ('climate_on','preconditioning','battery_heater_on')): return None
    s=str(r['charging_state']).lower()
    return s if s in ('charging','complete','completed','disconnected') else None

def eligible(r, anchor):
    if mode(anchor) is None or mode(r)!=mode(anchor): return False
    if any(num(r[k]) is None for k in ('battery_temp_c','outside_temp_c')): return False
    if abs(r['outside_temp_c']-anchor['outside_temp_c'])>3: return False
    if mode(anchor)=='charging':
        p,q=num(r['charge_input_kw']),num(anchor['charge_input_kw'])
        if p is None or q is None or q<=0 or p<=0 or abs(p-q)>0.3: return False
    return True

def quantile(vals,p):
    v=sorted(vals); i=(len(v)-1)*p; a=int(i); b=min(a+1,len(v)-1)
    return v[a]+(v[b]-v[a])*(i-a)

def rate(a,b): return (b['battery_temp_c']-a['battery_temp_c'])*1.8/((b['ts']-a['ts'])/3600)

def thermal(rows):
    if not rows: return {'status':'no_data'}
    end=rows[-1]; cutoff=end['ts']-3600
    current=[]
    for r in reversed(rows):
        if not eligible(r,end) or (current and not 0<current[-1]['ts']-r['ts']<=300): break
        current.append(r)
        if r['ts']<=cutoff: break
    if not current or not 3300<=end['ts']-current[-1]['ts']<=3900: return {'status':'no_continuous_comparable_current_hour'}
    start=current[-1]; actual=rate(start,end)
    # Nonoverlapping, earlier windows with comparable initial pack temperature,
    # ambient temperature and passive state throughout. No future samples.
    samples=[]; days=set(); anchor=None; prev=None
    for r in rows:
        if r['ts']>=start['ts']: break
        good=eligible(r,end)
        if not good or (prev is not None and not 0<r['ts']-prev['ts']<=300): anchor=None
        if good:
            if anchor is None and abs(r['battery_temp_c']-start['battery_temp_c'])<=3: anchor=r
            if anchor is not None and r['ts']-anchor['ts']>=3300:
                if r['ts']-anchor['ts']<=3900:
                    samples.append(rate(anchor,r)); days.add(datetime.fromtimestamp(anchor['ts'],timezone.utc).date())
                anchor=None
        prev=r
    out={'status':'collecting','observed_f_per_hour':round(actual,2),'windows':len(samples),'days':len(days)}
    if len(samples)<12 or len(days)<3: return out
    lo,hi=quantile(samples,.1),quantile(samples,.9)
    state='outside_historical_range' if actual<lo-1 or actual>hi+1 else 'within_watch_margin'
    out.update(status=state,p10_f_per_hour=round(lo,2),p90_f_per_hour=round(hi,2),median_f_per_hour=round(statistics.median(samples),2))
    return out

def evaluate(db, source_ts, now=None):
    now=time.time() if now is None else now; ts=num(source_ts)
    if ts is None or not 0<=now-ts<=180: return {'status':'stale_or_missing','findings':[]}
    deadline=time.monotonic()+6
    c=sqlite3.connect(Path(db).resolve().as_uri()+'?mode=ro',uri=True,timeout=2)
    c.row_factory=sqlite3.Row
    try:
        c.execute('PRAGMA query_only=ON'); c.set_progress_handler(lambda: int(time.monotonic()>deadline),10000)
        ids=c.execute("SELECT DISTINCT car_id,source FROM telemetry WHERE ts=?",(ts,)).fetchall()
        if len(ids)!=1 or ids[0][0] is None or ids[0][1]!='tessie_api': return {'status':'source_not_verified','findings':[]}
        import behavior_v42
        names={r[1] for r in c.execute("PRAGMA table_info(telemetry)")}
        extra=", ".join(k if k in names else "NULL AS "+k for k in behavior_v42.OPTIONAL)
        rows=list(c.execute(f"SELECT {FIELDS}, {extra} FROM telemetry WHERE car_id=? AND source='tessie_api' AND ts BETWEEN ? AND ? ORDER BY ts DESC LIMIT 60001",(ids[0][0],ts-21*86400,ts)))
    finally: c.close()
    if not rows or rows[0]['ts']!=ts: return {'status':'source_not_verified','findings':[]}
    # Ambiguous duplicates are excluded; gaps then invalidate continuous windows.
    unique=[]; i=0
    while i<len(rows):
        j=i+1
        while j<len(rows) and rows[j]['ts']==rows[i]['ts']: j+=1
        if j==i+1: unique.append(rows[i])
        i=j
    if not unique or unique[0]['ts']!=ts: return {'status':'ambiguous_current_sample','findings':[]}
    rows=list(reversed(unique)); end=rows[-1]; findings=[]; changes=[]
    for minutes,tolerance in ((15,180),(60,300),(360,900),(1440,1800)):
        target=ts-minutes*60
        candidates=[r for r in rows if abs(r['ts']-target)<=tolerance and num(r['battery_temp_c']) is not None]
        if not candidates or num(end['battery_temp_c']) is None: continue
        a=min(candidates,key=lambda r:abs(r['ts']-target)); delta=(end['battery_temp_c']-a['battery_temp_c'])*1.8
        changes.append({'nominal_minutes':minutes,'elapsed_minutes':round((ts-a['ts'])/60,1),'pack_delta_f':round(delta,1)})
    if changes:
        text='; '.join(f"{x['elapsed_minutes']:g} min: {x['pack_delta_f']:+.1f}°F" for x in changes)
        findings.append({'id':'TRENDS','severity':'info','text':'Battery snapshot changes: '+text+'. Endpoint comparisons, not continuous trends.'})
    t=thermal(rows)
    if t['status'] in ('outside_historical_range','within_watch_margin'):
        alert=t['status']=='outside_historical_range'
        findings.append({'id':'THERMAL','severity':'watch' if alert else 'info','text':f"Passive pack rate {t['observed_f_per_hour']:+.2f}°F/h; historical central 80% {t['p10_f_per_hour']:+.2f} to {t['p90_f_per_hour']:+.2f}°F/h ({t['windows']} nonoverlapping windows, {t['days']} UTC days). "+('Outside historical range plus watch margin; cause unconfirmed.' if alert else 'Within historical range plus watch margin. Not a fault assessment.')})
    elif t['status']=='collecting':
        findings.append({'id':'THERMAL','severity':'info','text':f"Passive pack rate {t['observed_f_per_hour']:+.2f}°F/h. Comparable history still collecting ({t['windows']} windows, {t['days']} days); no adaptive anomaly classification."})
    behavior, extra_findings = behavior_v42.evaluate(rows)
    findings.extend(extra_findings)
    return {'behavior_v42':behavior,'status':'ok','source_ts':ts,'history_rows':len(rows),'history_capped':len(rows)>=60000,'snapshot_changes':changes,'thermal':t,'findings':findings}

def enrich(result,f,report):
    if result.get('status')!='ok': return result
    findings=result['findings']
    for i,item in enumerate(f.get('deep_evidence',{}).get('historical',[])[:3]):
        if isinstance(item,dict) and isinstance(item.get('text'),str):
            findings.append({'id':'HIST'+str(i),'severity':'info','text':'Separate Tessie comparison: '+item['text'][:390]})
    for i,item in enumerate(f.get('alerts',[])[:3]):
        label=str(item).split(':',1)[0].upper()
        findings.append({'id':'ALERT'+str(i),'severity':'watch' if label in ('WATCH','WARNING','CRITICAL','HIGH','ALERT') else 'info','text':str(item)[:280]})
    # Model quality is reported independently, never used as a causal explanation.
    result['prediction_quality']=(report.get('prediction_quality') or [])[:12]
    for item in result['prediction_quality']:
        if item.get('unit')=='°F' and num(item.get('mae')) is not None and num(item.get('evaluated')) is not None and item['evaluated']>=10:
            findings.append({'id':'QUALITY','severity':'info','text':f"Recorded prediction error: {str(item.get('model'))[:65]}, MAE {item['mae']:.2f}°F over {item['evaluated']} evaluated records in the past 30 days. Records may overlap; not an independent validation score."})
            break
    return result

def prioritize(result):
    findings=result.get('findings',[])
    # All watch findings are retained; model may only choose the ordering of info findings.
    watch=[x for x in findings if x['severity']=='watch']; info=[x for x in findings if x['severity']!='watch']
    result['selection_backend']='deterministic'
    if len(info)>1:
        try:
            base='http://127.0.0.1:8895'
            with urllib.request.urlopen(base+'/health',timeout=3) as r: h=json.load(r)
            if h.get('backend')=='ghost-ai' and h.get('remote_reachable') is True:
                p={'model':'local','messages':[{'role':'system','content':'Rank the supplied verified findings by practical relevance for winter vehicle readiness. Return only a JSON array of all supplied IDs, each exactly once. Never add explanations or measurements.'},{'role':'user','content':json.dumps(info,ensure_ascii=False)}],'max_tokens':100,'temperature':0.05,'stream':False}
                req=urllib.request.Request(base+'/v1/chat/completions',data=json.dumps(p).encode(),headers={'Content-Type':'application/json'})
                with urllib.request.urlopen(req,timeout=115) as r: d=json.load(r)
                ids=json.loads(d['choices'][0]['message']['content']); byid={x['id']:x for x in info}
                if d.get('ghost_backend')=='ghost-ai' and isinstance(ids,list) and all(isinstance(x,str) for x in ids) and len(ids)==len(byid) and set(ids)==set(byid):
                    info=[byid[x] for x in ids];result['selection_backend']='ghost-ai';result['selection_model']=d.get('model')
        except Exception: pass
    result['findings']=watch+info
    return result

def render(result):
    if result.get('status')!='ok': return ''
    lines=[]; length=0
    for x in result.get('findings',[]):
        s=('Watch: ' if x['severity']=='watch' else '')+x['text']
        if length+len(s)>1450: continue
        lines.append(s);length+=len(s)+2
    return '\n\n'.join(lines)
