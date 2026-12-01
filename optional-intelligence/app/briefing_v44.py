"""Typed evidence briefing: model selects IDs only; code renders every factual claim."""
import json, urllib.request

BASE='http://127.0.0.1:8895'
NEXT={
 'THERMAL':'Compare the next eligible passive thermal window against matched historical conditions.',
 'EPISODE':'Track separate qualified thermal windows for persistence or recovery.',
 'CHARGE_POWER':'Check subsequent comparable charging windows before classifying a sustained input deviation.',
 'EPISODE_CHARGE_POWER':'Monitor the charging-power watch using separate qualified windows.',
 'PARK_DRAIN':'Evaluate the next eligible unplugged parked window before classifying SOC loss.',
 'EPISODE_PARK_DRAIN':'Monitor the parked-drain watch using separate qualified windows.',
 'TRENDS':'Compare later timestamped readings without inferring a continuous trend from endpoints.',
 'QUALITY':'Compare later resolved forecasts against measured outcomes; overlapping records are not independent.',
}

def next_check(item):
    key=item['id']; text=item['text'].lower()
    if key in NEXT:return NEXT[key]
    if key.startswith('HIST') and ('module' in text or 'spread' in text):
        return 'Compare subsequent module-temperature spreads under similar pack and outdoor temperatures; spread is not absolute pack temperature.'
    if key.startswith('HIST') and ('charging' in text or 'input' in text):
        return 'Collect additional comparable charging readings; reported input is not an independent wall-meter measurement.'
    return 'Recheck the underlying observation when fresh telemetry becomes available; do not infer a cause.'

def usable(adaptive):
    if adaptive.get('status')!='ok':return []
    items=adaptive.get('findings',[])
    if not isinstance(items,list):return []
    out=[]; seen=set()
    for item in items:
        if not isinstance(item,dict):continue
        k=item.get('id'); t=item.get('text'); severity=item.get('severity')
        if not isinstance(k,str) or not k or k in seen or not isinstance(t,str) or not t.strip():continue
        seen.add(k);out.append({'id':k,'text':t,'severity':'watch' if severity=='watch' else 'info'})
    return out

def validate_order(raw,items):
    ids=[x['id'] for x in items]
    try: order=json.loads(raw)
    except (ValueError,TypeError):return None
    if not isinstance(order,list) or not all(isinstance(x,str) for x in order):return None
    if len(order)!=len(ids) or set(order)!=set(ids):return None
    byid={x['id']:x for x in items}
    ordered=[byid[k] for k in order]
    # No model output can demote a watch beneath an informational finding.
    return sorted(ordered,key=lambda x:x['severity']!='watch')

def select(items,use_llm):
    # V4.4.1: one bounded priority decision; all other findings remain intact.
    default=sorted(items,key=lambda x:x['severity']!='watch')
    def fallback(reason):
        print('GHOST V4.4.1 selection fallback: '+reason,flush=True)
        return default,'deterministic',None
    if not use_llm or len(items)<2:return default,'deterministic',None
    watches=[x for x in default if x['severity']=='watch']
    eligible=watches or default
    if len(eligible)==1:return default,'deterministic',None
    if len(eligible)>26:return fallback('too_many_candidates')
    labels={chr(65+i):x for i,x in enumerate(eligible)}
    try:
        with urllib.request.urlopen(BASE+'/health',timeout=3) as r:h=json.load(r)
        if h.get('status')!='ok':return fallback('bridge_not_ready')
        enhanced=h.get('backend')=='ghost-ai' and h.get('remote_reachable') is True
        candidates=[{'choice':k,'evidence':x['text'][:320 if enhanced else 140]} for k,x in labels.items()]
        payload={'model':'local','messages':[
            {'role':'system','content':'Select the single most important verified finding for winter vehicle readiness. Prioritize an actionable deviation over routine observations. Insufficient data is not a confirmed anomaly. Return exactly one allowed capital letter, nothing else.'},
            {'role':'user','content':json.dumps(candidates,ensure_ascii=False,separators=(',',':'))+'\nAllowed letters: '+', '.join(labels)+'. Choose one letter only.'}],
            'max_tokens':12,'temperature':0.0,'stream':False,'chat_template_kwargs':{'enable_thinking':False}}
        req=urllib.request.Request(BASE+'/v1/chat/completions',data=json.dumps(payload).encode(),headers={'Content-Type':'application/json'})
        with urllib.request.urlopen(req,timeout=115) as r:d=json.load(r)
        backend=d.get('ghost_backend'); model=d.get('model')
        if backend not in ('ghost-ai','pi-local') or not isinstance(model,str) or not model:
            return fallback('missing_backend_metadata')
        raw=d['choices'][0]['message']['content']
        if not isinstance(raw,str):return fallback('invalid_content_type')
        choice=raw.strip()
        # Accept an exact label or JSON string containing exactly that label.
        if choice not in labels:
            try:choice=json.loads(choice)
            except (ValueError,TypeError):return fallback('invalid_choice_format_'+backend)
        if not isinstance(choice,str) or choice not in labels:return fallback('unknown_choice_'+backend)
        focus=labels[choice]
        ordered=[focus]+[x for x in default if x['id']!=focus['id']]
        print('GHOST V4.4.1 selection accepted: backend='+backend+' model='+model+' finding='+focus['id'],flush=True)
        return ordered,backend,model
    except Exception as exc:
        # Never log prompts, raw model responses or vehicle data.
        return fallback(type(exc).__name__)

def render(f,adaptive,use_llm=True):
    items=usable(adaptive)
    ordered,backend,model=select(items,use_llm)
    # Use only the existing typed readings. Never include legacy journal trend
    # beside the different primary telemetry comparison without alignment.
    age=f.get('telemetry_age_sec',999999)
    stale=not isinstance(age,(int,float)) or not 0<=age<=180
    heading='Recorded operating picture (telemetry stale or age unknown).' if stale else 'Operating picture at the sampled time.'
    core=(heading+' Battery pack: '+str(f.get('pack','not available'))+'; outside: '+str(f.get('outside','not available'))+
          '; state of charge: '+str(f.get('soc','not available'))+'. Direct battery heater: '+str(f.get('heater','unknown'))+
          '; cabin climate: '+str(f.get('cabin_climate','unknown'))+'.\n'+
          'Charging evidence: '+str(f.get('charging','not available'))+'.\n'+
          'Right Now readiness: '+str(f.get('measured_right_now','not available'))+'; Next Departure projection: '+str(f.get('projected_departure','not available'))+'.')
    watches=sum(x['severity']=='watch' for x in ordered)
    if not ordered: summary='No fresh adaptive assessment is available. This is not a normal-behavior classification.'
    elif watches: summary=f'{watches} watch finding(s) in this assessment (not necessarily distinct incidents). A watch is not a diagnosis.'
    else: summary='No watch finding in the available adaptive assessment. Detectors with insufficient comparable evidence remain unclassified.'
    labels={'collecting':'collecting comparable history','no_comparable_current_window':'no eligible current window','no_continuous_comparable_current_hour':'no eligible continuous hour','outside_historical_range':'watch threshold crossed','watch':'watch threshold crossed','within_watch_margin':'within watch margin','no_watch_threshold_crossed':'watch threshold not crossed'}
    behavior=adaptive.get('behavior_v42') or {}
    statuses=[]
    for title,assessment in [('Thermal',adaptive.get('thermal') or {}),('Charging',behavior.get('CHARGE_POWER') or {}),('Parked drain',behavior.get('PARK_DRAIN') or {})]:
        statuses.append(title+': '+labels.get(assessment.get('status'),'assessment unavailable'))
    intro=core+'\n\nInvestigation status: '+summary+'\n'+'; '.join(statuses)+'.'
    if ordered:
        focus=ordered[0]
        intro+='\n\nPriority finding: '+focus['text']+'\nNext check: '+next_check(focus)
    # Existing winter dashboard voice path truncates at 2400 characters.
    # Preserve the complete report separately; short version prioritizes watches.
    rest=[('Watch: ' if x['severity']=='watch' else '')+x['text'] for x in ordered[1:]]
    full=intro+ ('\n\nAdditional verified findings:\n'+'\n\n'.join(rest) if rest else '')
    short=intro
    if rest:
        short+='\n\nAdditional verified findings:'
        omitted=0
        for line in rest:
            if len(short)+2+len(line)<=2220:short+='\n\n'+line
            else:omitted+=1
        if omitted:short+=f'\n\n{omitted} additional finding(s) retained in the full briefing record.'
    metadata={'version':'4.4','selection_backend':backend,'selection_model':model,'ordered_ids':[x['id'] for x in ordered],
              'watch_findings':watches,'generation_method':'validated_id_selection_and_deterministic_render','full_text':full}
    return short,metadata,ordered
