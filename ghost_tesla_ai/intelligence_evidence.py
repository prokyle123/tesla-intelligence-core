"""Pure evidence and freshness rules shared by runtime and offline verification."""
import hashlib,json,math,re

MODEL='gpt-6.1-sol'
INSTRUCTIONS=(
    "You are GHOST, Kyle's Tesla monitoring assistant. Speak naturally in 2–4 short sentences, usually 45–85 words, at most 120. "
    "Lead with what matters in the supplied snapshot. Use plain conversational prose, no headings, inventory of flags, greeting or boilerplate disclaimers. "
    "Mention meaningful measured changes, charging or heating findings, outdoor conditions, local temperature predictions and departure outlook when evidence supports them; don't force every topic. "
    "Call model outputs predictions, never measurements. A readiness/confidence score is not a calibrated probability. "
    "Compare departure readiness only if a comparable prior forecast is supplied; don't invent improvement. "
    "Describe a temperature difference as warmer/cooler than outside, not proof of a cooling rate or its cause. "
    "Use only supplied numbers (you may round to whole units or one decimal), observations and confirmed findings. "
    "Do not invent diagnoses, weather, events, causes or actions. Suggest checking existing readings only when a confirmed finding warrants it. "
    "If no active supported finding exists, you may say 'No supported alert is active'; never guarantee that everything is safe or fault-free. "
    "Historical finding ages refer to that event, not the current snapshot. Mention missing/stale evidence only when it materially changes the conclusion. "
    "Do not mention calibration in routine briefings; it has its own progress display and change notifications. "
    "No vehicle control, links or markdown. For explicitly simulated evidence, say once that it is a simulation and do not report a real event."
)

def num(x):
    if isinstance(x,bool):return None
    try:y=float(x);return y if math.isfinite(y) else None
    except (ValueError,TypeError):return None

def fingerprint(payload):
    return hashlib.sha256(json.dumps(payload,sort_keys=True,separators=(',',':'),allow_nan=False).encode()).hexdigest()

def vehicle_key(car):return hashlib.sha256(json.dumps(str(car),sort_keys=True,separators=(',',':')).encode()).hexdigest()

def unsupported_numbers(text,payload):
    allowed=set()
    def walk(x):
        if isinstance(x,dict):
            for v in x.values():walk(v)
        elif isinstance(x,list):
            for v in x:walk(v)
        elif not isinstance(x,bool):
            values=re.findall(r'[-+]?\d[\d,]*(?:\.\d+)?',x) if isinstance(x,str) else [x]
            for v in values:
                v=num(str(v).replace(',',''))
                if v is not None:allowed.update((round(v,6),round(v,1),round(v)))
    walk(payload)
    return sorted({s for s in re.findall(r'[-+]?\d[\d,]*(?:\.\d+)?',text) if round(float(s.replace(',','')),6) not in allowed})

def numeric_claims_supported(text,payload):return not unsupported_numbers(text,payload)

def trends(rows):
    if not rows:return {}
    current=rows[-1];ts=current['ts'];out={}
    fields=('charging_state','plugged_in','battery_heater_on','climate_on','preconditioning','shift_state')
    candidates=[r for r in rows if r.get('car_id')==current.get('car_id') and 1500<=ts-r['ts']<=2100]
    if not candidates:return out
    earlier=min(candidates,key=lambda r:abs(ts-r['ts']-1800));path=[r for r in rows if earlier['ts']<=r['ts']<=ts]
    continuous=len(path)>=3 and all(0<b['ts']-a['ts']<=300 for a,b in zip(path,path[1:]))
    same_context=all(all(r.get(k)==current.get(k) and r.get(k) is not None for k in fields) for r in path)
    if continuous and same_context and all(num(r.get('battery_temp_c')) is not None for r in path):
        out['pack_change']={'from_observed_at':earlier['ts'],'to_observed_at':ts,'minutes':round((ts-earlier['ts'])/60,1),
            'earlier_pack_f':round(earlier['battery_temp_c']*1.8+32,1),'current_pack_f':round(current['battery_temp_c']*1.8+32,1),
            'change_f':round((current['battery_temp_c']-earlier['battery_temp_c'])*1.8,1),
            'change_magnitude_f':round(abs(current['battery_temp_c']-earlier['battery_temp_c'])*1.8,1),
            'direction':'cooled' if current['battery_temp_c']<earlier['battery_temp_c'] else 'warmed' if current['battery_temp_c']>earlier['battery_temp_c'] else 'unchanged',
            'continuous_observations':True,'same_observed_context':True}
    return out

def analysis_view(answer,car,current,quality,now,request_status=None):
    """Retain history; authorize speech only for a recent, context-matched proof."""
    value=dict(answer or {});observed=num(value.get('observed_at'));age=None if observed is None else now-observed
    correct_car=value.get('car_id')==str(car)
    verified=(correct_car and value.get('status')=='ready' and value.get('requested_model')==MODEL and value.get('model_verified') is True
              and value.get('streaming_response_completed') is True and bool(value.get('response_id'))
              and value.get('evidence_sha256')==value.get('expected_evidence_sha256') and bool(value.get('evidence_sha256')))
    if not correct_car:value={};verified=False;age=None
    state='UNAVAILABLE'
    if verified and age is not None and age>=0:
        state='LIVE' if age<=120 else 'RECENT' if age<=300 else 'HISTORICAL' if age<=3600 else 'STALE'
    snapshot=value.get('snapshot',{});compatible=True
    for field in ('heater_on','climate_on','preconditioning','plugged_in','charging_state'):
        if current.get(field)!=snapshot.get(field):compatible=False
    for field,tolerance in [('pack_f',2),('outside_f',3),('soc',2),('wall_kw',.3)]:
        a,b=num(current.get(field)),num(snapshot.get(field))
        if (a is None)!=(b is None) or a is not None and abs(a-b)>tolerance:compatible=False
    speech=bool(verified and state in ('LIVE','RECENT') and quality.get('fresh') and compatible)
    if verified and state in ('LIVE','RECENT') and not compatible:state='HISTORICAL'
    if not quality.get('fresh') and state in ('LIVE','RECENT'):state='STALE'
    value.pop('car_id',None);value.pop('snapshot',None)
    value.update(freshness=state,speech_allowed=speech,vehicle_key=vehicle_key(car),current_observed_at=quality.get('observed_at'),
                 request_status=request_status,age_seconds=age,cached=True)
    return value
