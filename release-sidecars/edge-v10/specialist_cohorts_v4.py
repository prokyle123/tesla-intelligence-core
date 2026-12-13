"""Development-only specialist work on the existing authenticated EDGE protocol."""
import json, math, os, time, tempfile, statistics, sqlite3
from pathlib import Path
from bisect import bisect_left
from contextlib import closing
from functools import lru_cache
import intelligence_research as intel
from ghost_tesla_ai import telemetry_registry as reg
DAY=86400
PANEL=Path('/var/lib/ghost-tesla-ai/expanded-research/worker-panels-v4.json')
CAMPAIGN='specialist-residual-v1'
FEATURE_REVISION='expanded-specialist-features-v3'

def finite(v): return type(v) in (int,float,bool) and math.isfinite(v)
def value(r,k):
    p=r.get(k)
    return float(p[0]) if p and finite(p[0]) else None

def mode(r):
    gear=(r.get('gear') or [None])[0]; speed=value(r,'speed_mph'); charge=(r.get('charge_state') or [None])[0]
    if gear in ('D','R') or (speed is not None and speed>0): return 'driving'
    if str(charge).lower()=='charging': return 'charging'
    return 'parked' if gear=='P' and speed==0 else 'unknown'

def vector(r,keys,ts):
    # Fixed scaling, explicit missing indicators, no identity or location.
    x=[1.,math.sin(2*math.pi*ts/DAY),math.cos(2*math.pi*ts/DAY)]
    for k,scale in keys:
        v=value(r,k)
        x.extend([max(-5.,min(5.,v/scale)) if v is not None else 0.,float(v is None)])
    return x

def columns(keys): return ['bias','utc_sin','utc_cos']+[n for k,s in keys for n in (k,k+'_missing')]

def prepare(now=None):
    now=time.time() if now is None else now
    end=int(now//DAY)*DAY
    vehicle=reg.latest_vehicle()
    rows=[]
    # Retain only relevant features in memory; scan the existing registry, not Tessie.
    needed=['ambient_c', 'battery_heater', 'cabin_c', 'capacity', 'charge_enable_request', 'charge_limit_pct', 'charge_port_open', 'charge_state', 'charger_power_kw', 'charger_requested_a', 'climate_active', 'display_state', 'door_fl', 'fan_code', 'gear', 'mirror_heaters_active', 'module_max_c', 'module_min_c', 'nominal_capacity_kwh', 'off_peak_enabled', 'pack_current_a', 'remaining_kwh', 'scheduled_charge_pending', 'seat_heat_front_left', 'seat_heat_front_right', 'soc', 'soc_pct', 'speed_mph', 'state_transition', 'steering_heater_active', 'temperature', 'tier', 'tire_fl_hard_warning', 'tire_fl_pressure', 'tire_fl_soft_warning', 'tire_fr_hard_warning', 'tire_fr_pressure', 'tire_fr_soft_warning', 'tire_recommended_front', 'tire_recommended_rear', 'tire_rl_hard_warning', 'tire_rl_pressure', 'tire_rl_soft_warning', 'tire_rr_hard_warning', 'tire_rr_pressure', 'tire_rr_soft_warning', 'vehicle_locked', 'vehicle_sentry_active', 'vehicle_user_present', 'window_fl', 'wiper_heater_active']
    with closing(reg.readonly(reg.STORE)) as db:
        for ts,raw in db.execute('SELECT measured,signals FROM observations WHERE vehicle=? AND source=? AND measured<? ORDER BY measured DESC LIMIT 48000',(vehicle,'tessie_api',end)):
            r={k:p for k,p in reg.decode_signals(raw).items() if k in needed and 0<=ts-p[2]<=300}
            rows.append((ts,r))
    rows.reverse(); times=[t for t,r in rows]; modes=[mode(r) for t,r in rows]
    base=[('ambient_c',30),('soc_pct',100),('charger_power_kw',30),('climate_active',1)]
    # Bounded numeric/Boolean feature panels; existing wire protocol and residual targets unchanged.
    # Missing indicators retained. Enum/unknown-unit route and charging signals are not coerced.
    domain_extras={
        'charging_soc':[('charge_port_open',1),('scheduled_charge_pending',1),('charge_enable_request',1),('off_peak_enabled',1),('charger_requested_a',32),('module_min_c',30),('battery_heater',1),('charge_limit_pct',100)],
        'cabin_thermal':[('vehicle_user_present',1),('seat_heat_front_left',3),('seat_heat_front_right',3),('steering_heater_active',1),('door_fl',10),('window_fl',10),('fan_code',10),('cabin_c',30)],
        'battery_module_min_thermal':[('battery_heater',1),('vehicle_user_present',1),('seat_heat_front_left',3),('mirror_heaters_active',1),('wiper_heater_active',1),('module_min_c',30),('module_max_c',30),('pack_current_a',100)],
        'state_transition':[('vehicle_user_present',1),('vehicle_locked',1),('vehicle_sentry_active',1),('door_fl',10),('display_state',100),('scheduled_charge_pending',1),('charge_port_open',1),('speed_mph',60)],
        'auxiliary_energy':[('vehicle_sentry_active',1),('vehicle_user_present',1),('vehicle_locked',1),('seat_heat_front_left',3),('seat_heat_front_right',3),('steering_heater_active',1),('mirror_heaters_active',1),('fan_code',10)],
    }
    assert all(k in reg.FIELDS for pairs in domain_extras.values() for k,_ in pairs)
    panels=[]
    def panel(name,unit,reference,keys,examples,preferred):
        # Predeclared rolling-origin development cohorts. Keep the final 20% of days untouched.
        days=sorted({int(e[0]//DAY) for e in examples})
        if len(days)<7:return
        hold=max(2,len(days)//5); dev=days[:-hold]; reserve=days[-hold]*DAY
        cols=columns(keys); n=len(cols)
        assert n<=32 and len(set(cols))==n
        base_indices=list(range(min(n,9 if name.startswith('tire_') else 3+2*len(base))))
        # Each family represents a distinct real model fit. Fixed strengths avoid tuning on the holdout.
        families={'bias':{'indices':[0],'ridge':.2}}
        for label,idx in [('base',base_indices),('expanded',list(range(n)))]:
            for penalty in (.1,.2,.4,.8,1.6):
                if not any(f['indices']==idx and f['ridge']==penalty for f in families.values()):
                    families[label+'_r'+str(penalty).replace('.','_')]={'indices':idx,'ridge':penalty}
        # Omit one feature pair at a time, with a fixed penalty; no selection on outcome.
        for i in range(len(base_indices),n-1,2):
            ix=[j for j in range(n) if j not in (i,i+1)]
            if len(families)>=16:break
            if not any(f['indices']==ix and f['ridge']==.4 for f in families.values()):
                families['omit_'+cols[i]]={'indices':ix,'ridge':.4}
        seen=set()
        for fraction in (.30,.35,.40,.45,.50,.55,.60,.65,.70,.75,.80):
            split=max(3,int(len(dev)*fraction))
            stop=min(len(dev),split+max(2,len(dev)//4))
            if split>=len(dev) or stop-split<2:continue
            cut=dev[split]*DAY; until=dev[stop]*DAY if stop<len(dev) else reserve
            train=[e for e in examples if e[1]<cut][-1024:]
            test=[e for e in examples if e[0]>=cut and e[1]<until][-384:]
            if len(train)<24 or len(test)<12 or len({int(e[0]//DAY) for e in train})<3 or len({int(e[0]//DAY) for e in test})<2:continue
            data=[[e[2],e[3],e[4],int(e[0]//DAY),e[5]] for e in test]
            training=[[*e[2],e[4]-e[3]] for e in train]
            identity=intel.identifier([CAMPAIGN,FEATURE_REVISION,name,cols,training,data,families])
            if identity in seen:continue
            seen.add(identity)
            # Desktop and mobile get real distinct cohorts. Do not duplicate the same work for utilization.
            group=preferred if len(seen)%2 else ('desktop' if preferred=='mobile' else 'mobile')
            panels.append(dict(id=identity,feature_revision=FEATURE_REVISION,domain=name,units=unit,reference=reference,columns=cols,feature_scales=keys,families=families,rows=training,calibration=data,train_end=train[-1][1],cutoff=test[-1][1],preferred=group,reserve=reserve,origin=cut))
    for domain,target,required,preferred in [('charging_soc','soc_pct','charging','desktop'),('auxiliary_energy','remaining_kwh','parked','mobile'),('cabin_thermal','cabin_c',None,'desktop'),('battery_module_min_thermal','module_min_c',None,'desktop'),('state_transition',None,None,'mobile')]:
        keys=base+domain_extras[domain]; ex=[]; i=0
        while i<len(rows)-1:
            t,r=rows[i]; j=bisect_left(times,t+1800,i+1)
            if j==len(rows):break
            m=modes[i]
            if m=='unknown' or (required and m!=required) or times[j]-t>1920 or any(times[k+1]-times[k]>300 for k in range(i,j)) or 'unknown' in modes[i:j+1]:i+=1;continue
            changed=any(s!=m for s in modes[i:j+1]); a=value(r,target) if target else None; b=value(rows[j][1],target) if target else None
            if domain=='state_transition': a=0.; b=float(changed); ref=0.
            elif a is None or b is None:i+=1;continue
            elif domain=='charging_soc':
                p=value(r,'charger_power_kw'); cap=value(r,'nominal_capacity_kwh'); limit=value(r,'charge_limit_pct')
                if changed or p is None or p<0 or cap is None or cap<=0:i+=1;continue
                ref=min(100.,a+100*p*(times[j]-t)/3600/cap)
                if limit is not None and limit>=a:ref=min(ref,limit)
            elif domain=='auxiliary_energy':
                if changed or any(str((rows[k][1].get('charge_state') or [''])[0]).lower()!='disconnected' for k in range(i,j+1)):i+=1;continue
                ref=a
            else:ref=a
            if abs(b-ref)<=30:ex.append((t,times[j],vector(r,keys,t),ref,b,a))
            i=j
        panel(domain,{'charging_soc':'percentage points','auxiliary_energy':'kWh','state_transition':'binary outcome score'}.get(domain,'°C'),'conditional charger physics' if domain=='charging_soc' else 'zero change / persistence',keys,ex,preferred)
    for wheel in ('fl','fr','rl','rr'):
        key='tire_'+wheel+'_pressure'; keys=[(key,4),('ambient_c',30),('speed_mph',60),('tire_'+wheel+'_soft_warning',1),('tire_'+wheel+'_hard_warning',1),('tire_recommended_'+('front' if wheel.startswith('f') else 'rear'),4),('vehicle_user_present',1)]; seen={}
        for t,r in rows:
            p=r.get(key)
            if p and finite(p[0]):seen.setdefault(p[2],(t,r,float(p[0])))
        pts=sorted(seen.items()); ex=[]
        for (stamp,(t,r,a)),(next_stamp,(u,_,b)) in zip(pts,pts[1:]):
            if t<next_stamp<=t+DAY and abs(b-a)<=5:ex.append((t,u,vector(r,keys,t),a,b,a))
        panel('tire_'+wheel,'provider pressure units','persistence',keys,ex,'mobile')
    # Daily BMS observations are an explicitly retrospective seven-day study.
    try:
        report=json.loads(PANEL.with_name('battery-aging-v1.json').read_text()); ds={}
        from datetime import datetime,timezone
        for d in report.get('daily_capacity',[]):
            t=datetime.fromisoformat(d['date']).replace(tzinfo=timezone.utc).timestamp()
            if finite(d.get('capacity_kwh')):ds[t]=d
        keys=[('capacity',100),('temperature',30),('soc',100)]; ex=[]; last=-1
        for t,d in sorted(ds.items()):
            if t<last or t+7*DAY not in ds:continue
            a=d['capacity_kwh']; b=ds[t+7*DAY]['capacity_kwh']; r={k:[d.get(v),None,t] for k,v in [('capacity','capacity_kwh'),('temperature','temperature_c'),('soc','soc_pct')]}
            ex.append((t+DAY,t+8*DAY,vector(r,keys,t),a,b,a));last=t+8*DAY
        # Deliberately use same minimum sample gate; small archive stays pending.
        panel('battery_aging','kWh','BMS persistence',keys,ex,'desktop')
    except (OSError,ValueError,KeyError,TypeError):pass
    output={'version':CAMPAIGN,'created_at':now,'panels':panels,'observations':len(rows),'production_approved':False}
    fd,tmp=tempfile.mkstemp(prefix='.worker-panels-',dir=PANEL.parent)
    try:
        with os.fdopen(fd,'w') as f:json.dump(output,f,allow_nan=False,separators=(',',':'));f.flush();os.fsync(f.fileno())
        os.chmod(tmp,0o640);os.replace(tmp,PANEL)
    finally:
        if os.path.exists(tmp):os.unlink(tmp)
    print('Specialist worker panels:',[(p['domain'],len(p['rows']),len(p['calibration'])) for p in panels])
    return output

@lru_cache(maxsize=2)
def _panel_doc(path,mtime,size):
    if size>40_000_000:return {}
    return json.loads(path.read_text())

def plan(db,now,version,wire_schema,panel_path=PANEL):
    if not panel_path.is_file():return 0
    st=panel_path.stat();doc=_panel_doc(panel_path,st.st_mtime_ns,st.st_size)
    if doc.get('version')!=CAMPAIGN or not 0<=now-doc['created_at']<=3*DAY:return 0
    eligible=set(); present=set(); powered_mobile=False
    for raw, in db.execute('SELECT capabilities FROM workers WHERE seen BETWEEN ? AND ?',(now-120,now)):
        try:
            caps=json.loads(raw); group=caps.get('intelligence_class'); tier=caps.get('tier',0)
            if group not in ('desktop','mobile'):continue
            present.add(group)
            if type(tier) is not int or tier<1:continue
            eligible.add(group)
            power=str((caps.get('monitoring') or {}).get('charging',''))
            if group=='mobile' and tier>=3 and (power in ('Charging','Full') or power.startswith('Connected')):powered_mobile=True
        except (ValueError,TypeError,AttributeError):continue
    if not eligible:return 0
    counts={g:0 for g in ('desktop','mobile')}
    for g,n in db.execute("""SELECT json_extract(s.spec,'$.model.worker_class'),count(*) FROM jobs j JOIN edge_studies s USING(id)
        WHERE j.state IN ('queued','leased') AND CASE WHEN json_valid(s.spec) THEN json_extract(s.spec,'$.model.campaign') END=? GROUP BY 1""",(CAMPAIGN,)):
        if g in counts:counts[g]=n
    limits={'desktop':6,'mobile':6 if powered_mobile else 2}
    count=0
    # Refill both classes independently; leave online but throttled devices their preferred work.
    for group in ('mobile','desktop'):
        if group not in eligible:continue
        pending=counts[group]; budget=min(4,max(0,limits[group]-pending))
        if not budget:continue
        planned=0
        for p in sorted(doc['panels'],key=lambda p:(p['preferred']!=group,p.get('origin',0),p['domain'])):
            if planned>=budget:break
            if p['preferred']!=group and p['preferred'] in present:continue
            job=p['id']
            if db.execute('SELECT 1 FROM jobs WHERE id=?',(job,)).fetchone():continue
            model=dict(version=version,protocol=intel.POLICY,feature_schema=reg.VERSION,specialist_feature_revision=p.get('feature_revision','v1'),specialist_feature_scales=p.get('feature_scales'),specialist_origin=p.get('origin'),tier='A',purpose='exploratory',campaign=CAMPAIGN,columns=p['columns'],families=p['families'],domain=p['domain'],source_model=p['domain'],worker_class=group,units=p['units'],question='Predeclared chronological specialist residual study; development cohort only, not prospective validation.',parent=None,reference_baseline=p['reference'])
            horizon='next' if p['domain'].startswith('tire_') else 'd7' if p['domain']=='battery_aging' else 'm30'
            spec=dict(schema=wire_schema,dataset=job,kind='study',scope=p['domain'],horizon=horizon,model=model,rows=p['rows'])
            db.execute("INSERT INTO jobs(id,dataset,kind,profile,priority) VALUES(?,?,'study',0,150)",(job,job))
            db.execute('INSERT INTO edge_studies VALUES(?,?,?,?,?,?,?,?,?,?,?)',(job,p['domain'],horizon,now,p['train_end'],p['cutoff'],job,intel.encode(spec),intel.encode(p['calibration']),'[]','{}'))
            planned+=1;count+=1
    return count

if __name__=='__main__':prepare()
