"""Additive, measured-data-only winter monitor. Never actuates or changes scores."""
from __future__ import annotations
from pathlib import Path
import collections,contextlib,copy,hashlib,json,math,os,sqlite3,statistics,subprocess,sys,threading,time,urllib.request
from flask import Blueprint,jsonify,request,send_from_directory

from .intelligence_evidence import trends, fingerprint, analysis_view, vehicle_key
from . import config, thermal_calibration, weather_context_v1

FRESH=300
LOCAL_BRIEFING_HISTORY=90*60  # historical display only; speech still requires fresh evidence
ROOT=Path(__file__).resolve().parents[1]
SCHEMA='''
CREATE TABLE IF NOT EXISTS winter_intelligence_events(id INTEGER PRIMARY KEY, event_key TEXT NOT NULL, at REAL NOT NULL, observed_at REAL NOT NULL, severity TEXT NOT NULL, category TEXT NOT NULL, message TEXT NOT NULL, resolved INTEGER NOT NULL DEFAULT 0, car_id TEXT NOT NULL);
CREATE INDEX IF NOT EXISTS winter_intelligence_event_at ON winter_intelligence_events(at);
CREATE TABLE IF NOT EXISTS winter_intelligence_forecasts(id INTEGER PRIMARY KEY,car_id TEXT NOT NULL,issued_at REAL NOT NULL,captured_at REAL NOT NULL,observed_at REAL NOT NULL,target_at REAL NOT NULL,horizon REAL NOT NULL,predicted_f REAL NOT NULL,source TEXT NOT NULL,mode TEXT,low_f REAL,high_f REAL,actual_f REAL,actual_at REAL,status TEXT NOT NULL DEFAULT 'PENDING', UNIQUE(car_id,issued_at,target_at,source));
CREATE TABLE IF NOT EXISTS winter_intelligence_state(key TEXT PRIMARY KEY,payload TEXT NOT NULL);
'''

def number(x):
    if x is None or isinstance(x,bool):return None
    try:v=float(x);return v if math.isfinite(v) else None
    except (TypeError,ValueError):return None

def fresh(ts,now,limit=FRESH):return number(ts) is not None and 0<=now-ts<=limit

def fahrenheit(x):return None if number(x) is None else float(x)*1.8+32

def passive(r):
    return str(r.get('shift_state','')).upper()=='P' and all(r.get(k) in (0,False) for k in ('battery_heater_on','climate_on','preconditioning')) and r.get('speed_kmh') is not None and abs(r['speed_kmh'])<2

def power(r):
    values=[number(r.get(k)) for k in ('charge_input_kw','charger_power_kw')];values=[v for v in values if v is not None]
    return max(values) if values else None

def context(r):return (r.get('car_id'),r.get('charging_state'),r.get('battery_heater_on'),r.get('climate_on'),r.get('preconditioning'),str(r.get('shift_state')))

def robust(values):
    values=[v for v in values if number(v) is not None]
    if len(values)<12:return None
    median=statistics.median(values);mad=statistics.median(abs(x-median) for x in values)
    return median,1.4826*mad,len(values)

def cold_soak_message(measured,learned,minutes):
    """Explain the existing thermal alert without treating a zero median of
    short/quantized measurements as a dependable hourly cooling baseline.
    This affects message wording only, never alert thresholds or detector state.
    """
    if number(measured) is None:
        return 'Rapid pack cooling was flagged, but the observed rate is unavailable. Its cause is unconfirmed.'
    interval=(' over approximately %.0f minutes'%minutes) if number(minutes) is not None else ''
    lead='The battery is cooling at an estimated %.1f degrees Fahrenheit per hour. '%abs(float(measured))
    if not learned:
        return lead+'A comparable historical cooling baseline is unavailable; the cause is unconfirmed.'
    median,dispersion,count=learned
    if abs(median)<0.15:
        return (lead+'Matched short-interval readings have a near-flat median at sensor precision '
                'across %d samples. They do not establish a reliable usual hourly cooling rate; '
                'confirm with longer observations. The cause remains unconfirmed.'%count)
    return (lead+'Matched historical short-interval median: %.1f°F per hour across %d samples. '
            'These short samples are only a provisional comparison, not proof of a cause.'%(median,count))

def valid_forecasts(board,now):
    issued=number(board.get('generated_at'))
    if not fresh(issued,now,120):return []
    return [f for f in board.get('forecast',[]) if f.get('hours') in (1,3,6) and number(f.get('pack_f')) is not None and number(f.get('target_ts')) is not None and f['target_ts']>now and abs(f['target_ts']-issued-f['hours']*3600)<=2 and isinstance(f.get('source'),str) and f['source']]

class Detector:
    def __init__(self,state=None):self.state=state or {};self.last={}
    def evaluate(self,rows,board,now,scored=()):
        if not rows:return [],{'fresh':False,'reason':'Missing telemetry','supported':[]}
        r=rows[-1];car=str(r.get('car_id',''));ts=r['ts'];quality={'fresh':fresh(ts,now),'observed_at':ts,'age_seconds':max(0,now-ts),'supported':[]}
        if not quality['fresh']:
            # This event reports missing data, not a stale vehicle measurement.
            state=self.state.setdefault(car+':telemetry-stale',{'active':False})
            events=[]
            if now-ts>600 and not state['active']:
                state.update(active=True,severity='ANOMALY')
                events=[{'event_key':'telemetry-stale','at':now,'observed_at':now,'severity':'ANOMALY','category':'system','message':'Telemetry is %.0f minutes old. Current vehicle conditions are unknown; stale temperatures are not being announced.'%((now-ts)/60),'resolved':0,'car_id':car}]
            return events,{**quality,'reason':'Stale telemetry; current vehicle alerts withheld'}
        if self.last.get(car)==ts:return [],quality
        self.last[car]=ts
        recent=[x for x in rows[:-1] if x.get('car_id')==r.get('car_id') and 0<ts-x['ts']<=600]
        baseline=[x for x in rows[:-1] if x.get('car_id')==r.get('car_id') and x['ts']<ts-600]
        pack=fahrenheit(r.get('battery_temp_c'));lo=fahrenheit(r.get('module_temp_min_c'));hi=fahrenheit(r.get('module_temp_max_c'))
        definitions={}
        def check(key,on,severity,category,message):
            definitions[key]=(on,severity,category,message)
            if on is not None:quality['supported'].append(key)
        check('telemetry-stale',False,'ANOMALY','system','Telemetry is stale; current conditions are unknown.')
        check('module-spread', None if lo is None or hi is None or hi<lo else hi-lo>12,('CRITICAL' if lo is not None and hi is not None and hi-lo>24 else 'ANOMALY'),'thermal',
              'Module temperature spread is %.1f°F; possible imbalance or sensor differences. Check the individual readings.'%(hi-lo if lo is not None and hi is not None else 0))
        check('pack-module-disagreement',None if pack is None or lo is None or hi is None or hi<lo else pack<lo-5 or pack>hi+5,'ANOMALY','thermal',
              'Pack temperature %.1f°F differs from the measured module range; sensor disagreement is confirmed, its cause is uncertain.'%(pack or 0))
        # Reuse the existing browser's plausibility bounds, not a new score policy.
        extreme=pack is not None and (pack< -45 or pack>160)
        independent=lo is not None and hi is not None and pack is not None and lo-5<=pack<=hi+5
        check('extreme-pack',None if pack is None or not independent else extreme,'CRITICAL','thermal',
              'Confirmed extreme pack reading %.1f°F, supported by module sensors. Check the vehicle promptly; no vehicle control is performed.'%(pack or 0))
        heater_known=r.get('battery_heater_on') in (0,1)
        insufficient=any(r.get(k)==1 for k in ('battery_heater_no_power','not_enough_power_to_heat'))
        check('heater-power',insufficient if heater_known and all(r.get(k) in (0,1) for k in ('battery_heater_no_power','not_enough_power_to_heat')) else None,'ANOMALY','thermal',
              'Tesla reports battery-heating power unavailable. Wall power is %s kW; cabin demand or supply limits are possible causes, not confirmed causes.'%('unknown' if power(r) is None else '%.2f'%power(r)))
        states=[str(x.get('charging_state','')).lower() for x in recent]
        charging=str(r.get('charging_state','')).lower();soc=number(r.get('battery_level'));limit=number(r.get('charge_limit_soc'))
        stop=None
        if r.get('plugged_in') in (0,1) and soc is not None and limit is not None and charging:
            stop=r.get('plugged_in')==1 and charging not in ('charging','complete','charging_complete','fully_charged') and soc<limit-2 and ('charging' in states or self.state.get(car+':charging-interruption',{}).get('active'))
        check('charging-interruption',stop,'ANOMALY','charging','Charging stopped while plugged in at %.1f%% SOC, below the %.1f%% target. Supply interruption or an intentional schedule are possible; check charging status.'%(soc or 0,limit or 0))
        watts=power(r)
        compatible=[x for x in baseline if context(x)==context(r) and number(x.get('battery_level')) is not None and abs(x['battery_level']-(soc or 0))<10 and number(x.get('charger_voltage')) is not None and number(r.get('charger_voltage')) is not None and abs(x['charger_voltage']-r['charger_voltage'])<20]
        normal=robust([power(x) for x in compatible if power(x) is not None and power(x)>0.2])
        drop=None
        if charging=='charging' and passive(r) and soc is not None and soc<85 and normal and watts is not None:
            drop=watts<normal[0]*.5 and watts<normal[0]-max(.3,4*normal[1])
        check('charging-power-drop',drop,'SUDDEN CHANGE','charging','Charging power is %s kW versus a comparable historical median of %s kW. This is a measured reduction; the cause is uncertain.'%(str(round(watts,2)) if watts is not None else 'unknown',str(round(normal[0],2)) if normal else 'unknown'))
        rates=[]
        for x,y in zip(baseline,baseline[1:]):
            dt=y['ts']-x['ts']
            if 30<=dt<=300 and context(x)==context(y)==context(r) and passive(x) and passive(y) and all(number(z.get('battery_temp_c')) is not None for z in (x,y)):
                rates.append((y['battery_temp_c']-x['battery_temp_c'])*1.8*3600/dt)
        learned=robust(rates);measured=None
        # Use several minutes to avoid treating one quantized sensor step as a thermal trend.
        prev=next((x for x in reversed(recent) if 240<=ts-x['ts']<=600 and context(x)==context(r)),None)
        if prev and pack is not None and number(prev.get('battery_temp_c')) is not None:measured=(pack-fahrenheit(prev['battery_temp_c']))*3600/(ts-prev['ts'])
        cold=None
        if passive(r) and prev and all(passive(x) and context(x)==context(r) for x in recent) and learned and measured is not None:
            trip = min(-3, learned[0] - max(3, 4 * learned[1]))
            # Keep an incident active through the deadband. Require evidence
            # that cooling has returned nearer the context baseline.
            cold = measured < trip if measured < trip or measured >= trip + 1.5 else None
        check('accelerated-cold-soak',cold,'ANOMALY','thermal',cold_soak_message(measured,learned,(ts-prev['ts'])/60 if prev else None))
        sudden=None
        if prev and pack is not None and number(prev.get('battery_temp_c')) is not None and context(prev)==context(r) and passive(r):sudden=abs(pack-fahrenheit(prev['battery_temp_c']))>=8
        check('sudden-pack-change',sudden,'SUDDEN CHANGE','thermal','Pack temperature changed %s°F in %s minutes with unchanged observed context. Verify sensor agreement.'%('unknown' if prev is None or pack is None or fahrenheit(prev.get('battery_temp_c')) is None else round(pack-fahrenheit(prev['battery_temp_c']),1),'unknown' if prev is None else round((ts-prev['ts'])/60,1)))
        # Forward errors only from predictions recorded before their target, and context-valid resolutions.
        valid_errors=[x['actual_f']-x['predicted_f'] for x in scored if x.get('status')=='SCORED' and x.get('actual_at',0)<=ts-600]
        error_baseline=robust(valid_errors);latest_error=next((x for x in reversed(scored) if x.get('status')=='SCORED' and fresh(x.get('actual_at'),ts,300)),None)
        mismatch=None
        if latest_error and error_baseline:mismatch=abs((latest_error['actual_f']-latest_error['predicted_f'])-error_baseline[0])>max(5,4*error_baseline[1])
        check('forecast-error',mismatch,'ANOMALY','thermal','A previously saved, context-valid forecast differs unusually from the actual pack reading. Review forecast accuracy; this is not proof of a vehicle fault.')
        energy_rates=[]
        for x,y in zip(baseline,baseline[1:]):
            dt=y['ts']-x['ts'];distance=None if number(y.get('odometer_km')) is None or number(x.get('odometer_km')) is None else y['odometer_km']-x['odometer_km']
            if 30<=dt<=300 and distance is not None and distance>.2 and str(x.get('shift_state')).upper()==str(y.get('shift_state')).upper()=='D' and context(x)==context(y)==context(r) and all(number(z.get('lifetime_energy_used_kwh')) is not None for z in (x,y)):
                energy=y['lifetime_energy_used_kwh']-x['lifetime_energy_used_kwh']
                if energy>=0:energy_rates.append(energy*1000/(distance*.621371))
        energy_normal=robust(energy_rates);energy_spike=None
        if prev and str(r.get('shift_state')).upper()=='D' and energy_normal and context(prev)==context(r) and all(number(x.get(k)) is not None for x in (prev,r) for k in ('odometer_km','lifetime_energy_used_kwh')):
            distance=(r['odometer_km']-prev['odometer_km'])*.621371;used=r['lifetime_energy_used_kwh']-prev['lifetime_energy_used_kwh']
            if distance>1 and used>=0:energy_spike=used*1000/distance>energy_normal[0]+max(150,4*energy_normal[1])
        check('energy-consumption',energy_spike,'ANOMALY','system','Measured energy per mile is unusually high relative to recorded drives in the same observed heater/climate context. Weather, traffic and route differences remain possible explanations.')
        dep=board.get('departure',{});dsoc=number(dep.get('departure_soc'));validdep=dep.get('departure_ts') is not None and dep['departure_ts']>now
        check('departure-soc-invalid',(dsoc<0 or dsoc>100) if dsoc is not None and validdep else None,'ANOMALY','system','The local departure SOC prediction is outside 0–100 percent. Treat the forecast as unavailable; actual SOC was not changed.')
        current_score=number((board.get('now_score') or {}).get('score'));score_prev=self.state.get(car+':score',{})
        deteriorating=None
        if current_score is not None and score_prev and 0<ts-score_prev.get('ts',0)<=600 and score_prev.get('context')==list(context(r)):
            deteriorating=current_score<=score_prev['score']-15
        check('readiness-drop',deteriorating,'SUDDEN CHANGE','system','The measured Right Now score has deteriorated by at least 15 points with unchanged observed operating context. Review the existing score breakdown.')
        if current_score is not None and (not score_prev or ts-score_prev.get('ts',0)>600):self.state[car+':score']={'score':current_score,'ts':ts,'context':list(context(r))}
        events=[]
        for key,(on,severity,category,message) in definitions.items():
            sk=car+':'+key;state=self.state.setdefault(sk,{'hits':0,'clear':0,'active':False,'severity':severity,'last_ts':None})
            for k,v in {'hits':0,'clear':0,'active':False,'severity':severity}.items():state.setdefault(k,v)
            last_ts = state.get('last_ts')
            if last_ts is not None and ts <= last_ts:
                continue
            if last_ts is None or ts - last_ts > FRESH or on is None:
                state.update(hits=0, clear=0)
            state['last_ts'] = ts
            if on is None:
                continue
            if on:
                state['hits']=(state['hits']+1) if state.get('candidate_severity')==severity else 1;state['candidate_severity']=severity;state['clear']=0
                if state['hits']>=(3 if severity=='CRITICAL' else 2) and (not state['active'] or (severity == 'CRITICAL' and state['severity'] != 'CRITICAL')):
                    state.update(active=True,severity=severity)
                    events.append({'event_key':key,'at':now,'observed_at':ts,'severity':severity,'category':category,'message':message,'resolved':0,'car_id':car})
            else:
                state['hits']=0;state['clear']+=1
                if state['active'] and state['clear']>=2:
                    state['active']=False
                    events.append({'event_key':key,'at':now,'observed_at':ts,'severity':'RECOVERY','category':category,'message':('Recovery: rapid readiness decline is no longer observed; the readiness score may still be low.' if key=='readiness-drop' else 'Recovery: '+key.replace('-',' ')+' no longer meets its alert criterion in two fresh observations.'),'resolved':1,'car_id':car})
        return events,quality

class Ledger:
    def __init__(self,path):
        self.path=Path(path);self.path.parent.mkdir(parents=True,exist_ok=True)
        with self.connect() as con:con.executescript(SCHEMA)
    @contextlib.contextmanager
    def connect(self):
        con=sqlite3.connect(self.path,timeout=2);con.row_factory=sqlite3.Row
        try:
            with con:yield con
        finally:con.close()
    def state(self,key,default=None):
        with self.connect() as con:r=con.execute('SELECT payload FROM winter_intelligence_state WHERE key=?',(key,)).fetchone()
        return json.loads(r[0]) if r else default
    def save(self,key,value):
        with self.connect() as con:con.execute('INSERT OR REPLACE INTO winter_intelligence_state VALUES(?,?)',(key,json.dumps(value,allow_nan=False)))
    def append_events(self,events):
        with self.connect() as con:
            for e in events:con.execute('INSERT INTO winter_intelligence_events(event_key,at,observed_at,severity,category,message,resolved,car_id) VALUES(:event_key,:at,:observed_at,:severity,:category,:message,:resolved,:car_id)',e)
    def events(self,limit=100,car=None):
        with self.connect() as con:
            query='SELECT * FROM winter_intelligence_events'+(' WHERE car_id=?' if car is not None else '')+' ORDER BY id DESC LIMIT ?'
            return [dict(x) for x in con.execute(query,(str(car),limit) if car is not None else (limit,))]
    def capture(self,board,row,now):
        issued=number(board.get('generated_at'));ts=number(row.get('ts'));pack=fahrenheit(row.get('battery_temp_c'));boardpack=number(board.get('current',{}).get('pack_f'))
        if str(board.get('source_car_id'))!=str(row.get('car_id')) or board.get('source_observed_at')!=ts:return
        if not fresh(issued,now,120) or not fresh(ts,now) or pack is None or boardpack is None or abs(pack-boardpack)>.2:return
        previous=self.state('last_capture:'+str(row['car_id']),0)
        if issued-previous<600:return
        with self.connect() as con:
            for f in board.get('forecast',[]):
                target=number(f.get('target_ts'));value=number(f.get('pack_f'));hours=number(f.get('hours'));bounds=f.get('range_f')
                if value is None or target is None or hours not in (1,3,6) or not issued<target or target<=now or abs(target-issued-hours*3600)>2 or not f.get('source'):continue
                low=high=None
                if isinstance(bounds,list) and len(bounds)==2 and all(number(v) is not None for v in bounds) and bounds[0]<=value<=bounds[1]:low,high=bounds
                con.execute('INSERT OR IGNORE INTO winter_intelligence_forecasts(car_id,issued_at,captured_at,observed_at,target_at,horizon,predicted_f,source,mode,low_f,high_f) VALUES(?,?,?,?,?,?,?,?,?,?,?)',
                            (str(row['car_id']),issued,now,ts,target,hours,value,f['source'],f.get('prediction_mode'),low,high))
        self.save('last_capture:'+str(row['car_id']),issued)
    def forecasts(self,car,limit=500):
        with self.connect() as con:return [dict(x) for x in con.execute('SELECT * FROM winter_intelligence_forecasts WHERE car_id=? ORDER BY issued_at DESC LIMIT ?',(str(car),limit))][::-1]
    def resolve(self,rows,now):
        if not rows:return
        bycar=collections.defaultdict(list)
        for r in rows:bycar[str(r['car_id'])].append(r)
        with self.connect() as con:
            pending=con.execute("SELECT * FROM winter_intelligence_forecasts WHERE status='PENDING' AND target_at+120<=? ORDER BY id LIMIT 1000",(now,)).fetchall()
            for f in pending:
                candidates=[r for r in bycar[f['car_id']] if number(r.get('battery_temp_c')) is not None and abs(r['ts']-f['target_at'])<=120 and r['ts']<=now]
                if not candidates:
                    if now>f['target_at']+300:con.execute("UPDATE winter_intelligence_forecasts SET status='MISSING_OBSERVATION' WHERE id=?",(f['id'],))
                    continue
                actual=min(candidates,key=lambda r:abs(r['ts']-f['target_at']))
                interval=[r for r in bycar[f['car_id']] if f['observed_at']<=r['ts']<=actual['ts']]
                valid=f['issued_at']<f['target_at'] and f['captured_at']<f['target_at'] and f['observed_at']<=f['issued_at'] and interval and interval[0]['ts']<=f['issued_at'] and all(b['ts']-a['ts']<=300 for a,b in zip(interval,interval[1:]))
                if 'passive' in str(f['mode']) or f['mode']=='parked_conditional':
                    valid=valid and all(passive(r) for r in interval) and len({context(r) for r in interval})==1
                status='SCORED' if valid else 'CONTEXT_CHANGED_OR_GAP'
                con.execute('UPDATE winter_intelligence_forecasts SET actual_f=?,actual_at=?,status=? WHERE id=?',(fahrenheit(actual['battery_temp_c']),actual['ts'],status,f['id']))

TELEMETRY_FIELDS='ts,car_id,battery_temp_c,outside_temp_c,inside_temp_c,battery_level,charge_limit_soc,charging_state,plugged_in,battery_heater_on,climate_on,preconditioning,shift_state,speed_kmh,charger_power_kw,charge_input_kw,pack_power_kw,charger_voltage,module_temp_min_c,module_temp_max_c,battery_heater_no_power,not_enough_power_to_heat,lifetime_energy_used_kwh,odometer_km'

def read_rows(path,now):
    with contextlib.closing(sqlite3.connect(Path(path).as_uri()+'?mode=ro',uri=True,timeout=2)) as con:
        con.row_factory=sqlite3.Row;con.execute('PRAGMA query_only=ON')
        latest=con.execute("""SELECT car_id,source FROM telemetry WHERE source!='tessie_history'
                              ORDER BY ts DESC LIMIT 1""").fetchone()
        if not latest:return []
        return [dict(r) for r in con.execute('SELECT '+TELEMETRY_FIELDS+' FROM telemetry WHERE car_id=? AND source=? AND ts BETWEEN ? AND ? ORDER BY ts DESC LIMIT 12000',(latest['car_id'],latest['source'],now-48*3600,now))][::-1]

def legacy_forecasts(car,path=config.DATA_DIR/'calibration'/'forecast_observations.sqlite3'):
    """Existing frozen recorder outputs, never reconstructed historical guesses."""
    if not Path(path).is_file():return []
    try:
        with contextlib.closing(sqlite3.connect(Path(path).as_uri()+'?mode=ro',uri=True,timeout=.3)) as con:
            con.row_factory=sqlite3.Row;con.execute('PRAGMA query_only=ON')
            rows=con.execute("SELECT id,issued_at,target_ts,predicted_f,actual_f,status,label,forecast_source,prediction_mode FROM observations WHERE car_id=? AND label IN ('h1','h3','h6') AND issued_at<target_ts ORDER BY issued_at DESC LIMIT 500",(str(car),)).fetchall()
        return [{'id':'legacy-'+str(r['id']),'issued_at':r['issued_at'],'target_at':r['target_ts'],'horizon':int(r['label'][1:]),'predicted_f':r['predicted_f'],'actual_f':r['actual_f'],'status':'LEGACY_'+r['status'],'source':r['forecast_source'],'mode':r['prediction_mode'],'observation_tolerance_seconds':600} for r in rows]
    except (sqlite3.Error,OSError,ValueError):return []

def summary(board,quality,events):
    if not quality.get('fresh'):return 'Current analysis unavailable: '+quality.get('reason','telemetry missing')+'. Existing local forecasts and Qwen remain available with their own freshness labels.'
    c=board.get('current',{});dep=board.get('departure',{});parts=[]
    for label,key,unit in [('Pack','pack_f','°F'),('Outside','outside_f','°F'),('SOC','soc','%')]:
        if number(c.get(key)) is not None:parts.append('%s %.1f%s'%(label,c[key],unit))
    parts.append('Departure forecast confidence: '+str(dep.get('confidence','unavailable'))+'.')
    if dep.get('departure_pack_f') is not None:parts.append('Projected departure pack %.1f°F; existing local forecast, not a measurement.'%dep['departure_pack_f'])
    if board.get('thermal_recovery') and board.get('forecast'):
        parts.append('The pack outlook is conditional on the current parking and charging state during post-drive recovery.')
    if events:parts.append(events[0]['message'])
    else:parts.append('No newly confirmed anomaly. Unsupported checks do not establish normal operation.')
    return ' '.join(parts)

def cloud_payload(board,quality,events):
    # Explicit allowlist. No vehicle ID, location, raw_json, routes or free-form raw history.
    c=board.get('current',{});dep=board.get('departure',{})
    return {'observed_at':quality.get('observed_at'),'trends':board.get('verified_trends',{}),
            'readiness':board.get('verified_readiness',{}),'active_findings':board.get('verified_active',[]),
            'weather':{k:(board.get('weather') or {}).get(k) for k in ('status','forecast_low_f','outlook')},
            'telemetry_age_seconds':quality.get('age_seconds'),
            'measurements':{**{k:number(c.get(k)) for k in ('soc','pack_f','outside_f','module_spread_f','wall_kw','pack_kw')},
                'charging_input_w':None if number(c.get('wall_kw')) is None else round(c['wall_kw']*1000),
                'charging_input_w_approx':None if number(c.get('wall_kw')) is None else round(c['wall_kw']*10)*100,
                'net_pack_w':None if number(c.get('pack_kw')) is None else round(c['pack_kw']*1000),
                'net_pack_w_approx':None if number(c.get('pack_kw')) is None else round(c['pack_kw']*10)*100,
                'pack_above_outside_f':None if number(c.get('pack_f')) is None or number(c.get('outside_f')) is None else round(c['pack_f']-c['outside_f'],1),
                'pack_outside_difference_magnitude_f':None if number(c.get('pack_f')) is None or number(c.get('outside_f')) is None else round(abs(c['pack_f']-c['outside_f']),1)},
            'observed_flags':{k:c.get(k) if isinstance(c.get(k),bool) else None for k in ('heater_on','climate_on','preconditioning','plugged_in')},
            'departure_forecast':{k:number(dep.get(k)) for k in ('departure_soc','arrival_soc','departure_pack_f','confidence','charge_target_soc')},
            'forecast_sources':[{'hours':f.get('hours'),'pack_f':f.get('pack_f'),'source':f.get('source'),'prediction_mode':f.get('prediction_mode')} for f in board.get('forecast',[])],
            'confirmed_findings':[{'key':e['event_key'],'severity':e['severity'],'age_seconds':max(0,time.time()-e['observed_at']),'measured_explanation':e['message']} for e in events[:5]]}

class Runtime:
    def __init__(self,path,cloud_enabled=True):
        self.path=Path(path);self.ledger=Ledger(path);self.detector=Detector(self.ledger.state('detector',{}));self.lock=threading.Lock();self.cache={};self.cloud_busy=False;self.cloud_enabled=cloud_enabled
    def cycle(self,board,rows,now):
        with self.lock:
            original_board=board;board=copy.deepcopy(board);board['forecast']=valid_forecasts(board,now)
            if rows:
                r=rows[-1];c=board.setdefault('current',{});pack=fahrenheit(r.get('battery_temp_c'))
                aligned=board.get('source_observed_at')==r['ts'] and str(board.get('source_car_id'))==str(r['car_id']) and pack is not None and number(c.get('pack_f')) is not None and abs(pack-c['pack_f'])<=.2
                c.update(module_spread_f=None if number(r.get('module_temp_min_c')) is None or number(r.get('module_temp_max_c')) is None else (r['module_temp_max_c']-r['module_temp_min_c'])*1.8,pack_f=pack,outside_f=fahrenheit(r.get('outside_temp_c')),cabin_f=fahrenheit(r.get('inside_temp_c')),soc=number(r.get('battery_level')),wall_kw=power(r),pack_kw=number(r.get('pack_power_kw')),
                         heater_on=None if r.get('battery_heater_on') not in (0,1) else bool(r['battery_heater_on']),climate_on=None if r.get('climate_on') not in (0,1) else bool(r['climate_on']),
                         preconditioning=None if r.get('preconditioning') not in (0,1) else bool(r['preconditioning']),plugged_in=None if r.get('plugged_in') not in (0,1) else bool(r['plugged_in']))
                if not aligned:
                    board.update(forecast=[], departure={}, now_score={}, score=None, score_available=False)
                board.update(source_car_id=str(r['car_id']),source_observed_at=r['ts'])
            self.ledger.resolve(rows,now)
            forecasts=self.ledger.forecasts(rows[-1]['car_id']) if rows else []
            events,quality=self.detector.evaluate(rows,board,now,forecasts)
            # Calibration change notices are separate deterministic events. Establish an initial baseline silently.
            calibration=thermal_calibration.vehicle_status(board.get('source_car_id'),now)
            previous=self.ledger.state('calibration_status:'+str(board.get('source_car_id')), {}) or {}
            prior_health=self.ledger.state('calibration_health',None)
            calibration_health=calibration.get('freshness')
            if rows and prior_health is not None and prior_health!=calibration_health:
                events.append({'event_key':'calibration-evaluation-health','at':now,'observed_at':now,'severity':'RECOVERY' if calibration_health=='RECENT' else 'ANOMALY','category':'system','message':'Calibration evaluation '+('has recovered.' if calibration_health=='RECENT' else 'is unavailable or stale. Approved ranges are withheld; see calibration progress.'),'resolved':int(calibration_health=='RECENT'),'car_id':str(rows[-1]['car_id'])})
            self.ledger.save('calibration_health',calibration_health)
            states={g['scenario']+':'+g['label']:g['status'] for g in calibration.get('groups',[])}
            if calibration.get('freshness')=='RECENT' and rows:
                for key,state in states.items():
                    if key in previous and previous[key]!=state:
                        scenario,label=key.split(':')
                        events.append({'event_key':'calibration-'+key,'at':now,'observed_at':now,'severity':'RECOVERY' if state=='CALIBRATED' else 'INFO','category':'system',
                            'message':f'Temperature range status changed for {scenario.replace("_"," ")} {label}: {state.replace("_"," ").lower()}. See calibration progress.',
                            'resolved':int(state=='CALIBRATED'),'car_id':str(rows[-1]['car_id'])})
                self.ledger.save('calibration_status:'+str(board.get('source_car_id')),states)
            self.ledger.append_events(events);self.ledger.save('detector',self.detector.state)
            board['verified_trends']=trends(rows)
            board['verified_active']=[{'key':k.split(':',1)[-1],'severity':v.get('severity')} for k,v in self.detector.state.items() if rows and k.startswith(str(rows[-1]['car_id'])+':') and v.get('active')]
            old=self.ledger.state('readiness_comparison',{}) or {}
            departure=board.get('departure',{})
            board['verified_readiness']={'right_now_score':number((board.get('now_score') or {}).get('score')), 'departure_readiness_score':number(board.get('score')), 'departure_confidence_score':number(departure.get('confidence')), 'score_meaning':'local heuristic score; not a calibrated probability'}
            if (old.get('car_id')==board.get('source_car_id') and old.get('departure_ts')==departure.get('departure_ts')
                    and old.get('scenario')==board.get('parked_scenario_kind') and fresh(old.get('at'),now,3600)
                    and now-old['at']>=600 and number(old.get('departure_pack_f')) is not None
                    and number(old.get('departure_soc')) is not None):
                board['verified_readiness']['prior_forecast']={k:old.get(k) for k in ('at','departure_soc','departure_pack_f','departure_ts','departure_readiness_score')}
            if not old or now-old.get('at',0)>=600:
                self.ledger.save('readiness_comparison',{'car_id':board.get('source_car_id'),'at':now,'scenario':board.get('parked_scenario_kind'),'departure_readiness_score':number(board.get('score')),**{k:departure.get(k) for k in ('departure_ts','departure_soc','departure_pack_f')}})
            self.current_board=board;self.current_quality=quality;self.current_car=str(rows[-1]['car_id']) if rows else None
            if rows:self.ledger.capture(original_board,rows[-1],now)
            car=str(rows[-1]['car_id']) if rows else None
            prior=self.ledger.state('cloud',{}) or {};success=self.ledger.state('cloud_last_success',{}) or {}
            if prior.get('car_id')!=car:prior={}
            prior['last_success_at']=success.get('at') if success.get('car_id')==car else None;local=self.local_qwen(now)
            self.cache={'generated_at':now,'scenario':board.get('parked_scenario_kind'),'vehicle_key':vehicle_key(car),'calibration':calibration,'quality':quality,'local_summary':summary(board,quality,events),
                        'active':[{'key':k[len(car)+1:],'severity':v.get('severity')} for k,v in self.detector.state.items() if car is not None and k.startswith(car+':') and v.get('active')],
                        'events':self.ledger.events(car=car) if car is not None else [],'forecast':board.get('forecast',[]) if quality.get('fresh') else [],
                        'history':[{'ts':r['ts'],'pack_f':fahrenheit(r.get('battery_temp_c')),'outside_f':fahrenheit(r.get('outside_temp_c')),'cabin_f':fahrenheit(r.get('inside_temp_c')),
                                    'heater':r.get('battery_heater_on'),'charging':str(r.get('charging_state','')).lower()=='charging'} for r in rows],
                        'previous_forecasts':forecasts+(legacy_forecasts(rows[-1]['car_id']) if rows else []),'ai':prior,'local_qwen':local,'sun_events':[],
                        'limitations':['Sunrise/sunset unavailable from the existing hourly feed.','Forecast bands are model-derived planning ranges, not calibrated coverage.','Anomaly confirmation thresholds are advisory; readiness scores and vehicle control are unchanged.']}
            if rows and self.cache['history'] and self.cache['history'][-1]['ts']!=rows[-1]['ts']:
                r=rows[-1];self.cache['history'].append({'ts':r['ts'],'pack_f':fahrenheit(r.get('battery_temp_c')),'outside_f':fahrenheit(r.get('outside_temp_c')),'cabin_f':fahrenheit(r.get('inside_temp_c')),'heater':r.get('battery_heater_on'),'charging':r.get('charging_state')=='Charging'})
            self.maybe_cloud(board,quality,events,now)
            return self.cache
    def local_qwen(self,now):
        try:
            p=Path('/var/lib/ghost-intelligence/briefing_v3.json');d=json.loads(p.read_text())
            at=number(d.get('generated_at'));source=number(d.get('source_ts'))
            if (d.get('mode')=='local_qwen' and at is not None and source is not None
                and fresh(at,now,LOCAL_BRIEFING_HISTORY) and source<=at
                and 0<=now-source<=LOCAL_BRIEFING_HISTORY):
                return {'mode':'local_qwen','at':at,'source_ts':source,'text':str(d.get('text',''))[:2400]}
        except (OSError,ValueError,TypeError):pass
        return {'mode':'unavailable','text':'Local cached Qwen briefing unavailable; deterministic measured summary remains active.'}
    def maybe_cloud(self,board,quality,events,now):
        if not self.cloud_enabled or not quality.get('fresh'):return
        gate=self.ledger.state('cloud_gate',{}) or {};last=gate.get('last_attempt',0);attempts=[t for t in gate.get('attempts',[]) if now-t<3600]
        pending=[e for e in gate.get('pending',[]) if fresh(e.get('observed_at'),now,3600) and str(e.get('car_id',board.get('source_car_id')))==str(board.get('source_car_id'))]
        if events:
            pending=(pending+[e for e in events if e.get('event_key')])[-5:];gate['pending']=pending;self.ledger.save('cloud_gate',gate)
        manual=self.ledger.state('cloud_refresh',0)>last
        if self.cloud_busy or now<gate.get('retry_after',0) or len(attempts)>=6 or now-last<300 or (not pending and not manual and now-gate.get('last_hourly',0)<900):return
        gate.update(last_attempt=now,attempts=attempts+[now],pending=[])
        if not pending:gate['last_hourly']=now
        self.ledger.save('cloud_gate',gate);self.cloud_busy=True;payload=cloud_payload(board,quality,pending)
        def request_cloud():
            diagnostic=None
            try:
                p=subprocess.run([sys.executable,str(ROOT/'ghost_tesla_ai/winter_cloud.py')],input=json.dumps(payload),capture_output=True,text=True,timeout=90)
                if len(p.stdout)>12000:raise ValueError()
                answer=json.loads(p.stdout)
                if not isinstance(answer,dict):raise ValueError()
                if answer.get('error_code')=='unsupported_numerical_claim':diagnostic=answer.get('guard_diagnostic')
                result={k:answer.get(k) for k in ('status','text','at','model','requested_model','model_verified','response_id','evidence_sha256','streaming_response_completed','error_code','http_status','metadata_warning')};result['observed_at']=quality.get('observed_at')
            except Exception:result={'status':'unavailable','at':time.time(),'error_code':'cloud_transport_unavailable'}
            result['car_id']=board.get('source_car_id')
            result['expected_evidence_sha256']=fingerprint(payload)
            result['snapshot']={k:board.get('current',{}).get(k) for k in ('soc','pack_f','outside_f','wall_kw','heater_on','climate_on','preconditioning','plugged_in','charging_state')}
            if result.get('status')=='ready' and (result.get('evidence_sha256')!=result['expected_evidence_sha256'] or result.get('streaming_response_completed') is not True or result.get('model_verified') is not True):result.update(status='unavailable',error_code='response_proof_failed')
            with self.lock:
                self.ledger.save('cloud',result)
                if isinstance(diagnostic,dict):self.ledger.save('cloud_last_rejection',{'at':result.get('at'),'observed_at':quality.get('observed_at'),'vehicle_key':vehicle_key(board.get('source_car_id')),'diagnostic':diagnostic,'evidence':payload})
                if result.get('status')=='ready':self.ledger.save('cloud_last_success',result)
                if result.get('status')!='ready':
                    gate=self.ledger.state('cloud_gate',{}) or {};gate['retry_after']=time.time()+(3600 if result.get('error_code') in ('subscription_sharing_usage_limit_exceeded','subscription_sharing_usage_unavailable','rate_limit_exceeded') else 600);self.ledger.save('cloud_gate',gate)
                self.cloud_busy=False
        threading.Thread(target=request_cloud,daemon=True,name='winter-cloud').start()

_runtime=None
bp=Blueprint('winter_intelligence',__name__)
_voice_demo_lock=threading.Lock()
_voice_demo_cache=None
_voice_demo_attempts=[]
_voice_demo_busy=False

def local_analysis_view(local,car,quality,now):
    """Use the already-generated local briefing; never treat stale AI prose as an alert."""
    local=local if isinstance(local,dict) else {}
    at=number(local.get('at'));observed=number(local.get('source_ts'))
    current=number(quality.get('observed_at'))
    body=local.get('text')
    body=body.strip()[:2400] if isinstance(body,str) else ''
    source_aligned=(current is not None and observed is not None and 0<=current-observed<=300)
    accepted=(local.get('mode')=='local_qwen' and bool(body) and fresh(at,now,LOCAL_BRIEFING_HISTORY)
              and observed is not None and at>=observed and 0<=now-observed<=LOCAL_BRIEFING_HISTORY)
    age=None if observed is None else now-observed
    freshness='UNAVAILABLE'
    if accepted:
        freshness='LIVE' if age<=120 and source_aligned else 'RECENT' if age<=300 and source_aligned else 'HISTORICAL'
        if not quality.get('fresh'):freshness='STALE'
    speech=bool(accepted and freshness in ('LIVE','RECENT') and quality.get('fresh') and source_aligned)
    return {'provider':'local_qwen','status':'ready' if accepted else 'unavailable',
            'model':'Local Qwen','requested_model':'local_qwen','text':body if accepted else '',
            'at':at,'observed_at':observed,'source_ts':observed,'age_seconds':age,
            'vehicle_key':vehicle_key(car),'current_observed_at':current,
            'freshness':freshness,'speech_allowed':speech,'cached':True,
            'request_status':'local_only'}

def voice_demo_cloud():
    # Fixed synthetic evidence only. Never query telemetry, create an event,
    # update the real AI cache, or change the real alert/analysis budget.
    payload={'telemetry_age_seconds':None,'measurements':{},'observed_flags':{},'departure_forecast':{},'forecast_sources':[],
             'confirmed_findings':[{'key':'SIMULATED-charging-demo','severity':'SIMULATED CRITICAL','age_seconds':0,
               'measured_explanation':'SIMULATED voice demonstration only, not a measured event. Explain briefly how GHOST would announce a hypothetical charging-power interruption. Explicitly say this is a simulation, no actual charging problem is being reported, and no action is needed for this test. No actual vehicle measurements were supplied. Do not infer a real vehicle condition.'}]}
    p=subprocess.run([sys.executable,'-B',str(ROOT/'ghost_tesla_ai/winter_cloud.py')],input=json.dumps(payload),capture_output=True,text=True,timeout=90)
    if p.returncode!=0 or len(p.stdout)>12000:raise ValueError('voice_test_transport_unavailable')
    return json.loads(p.stdout)

@bp.post('/api/v3/winter-intelligence/voice-test')
def voice_test_api():
    global _voice_demo_cache,_voice_demo_attempts,_voice_demo_busy
    headers={'Cache-Control':'private, no-store'}
    if not _runtime or not _runtime.cloud_enabled:
        return jsonify({'simulated':True,'error_code':'cloud_disabled','message':'Use the existing local GHOST voice test.'}),410,headers
    if request.headers.get('X-GHOST-Voice-Test')!='simulated' or request.headers.get('Sec-Fetch-Site')=='cross-site':
        return jsonify({'simulated':True,'error_code':'voice_test_request_rejected'}),403,headers
    data=request.get_json(silent=True)
    if request.content_length is None or request.content_length>1024 or not isinstance(data,dict) or set(data)!={'simulated'} or data['simulated'] is not True:
        return jsonify({'simulated':True,'error_code':'voice_test_requires_fixed_simulation'}),400,headers
    now=time.time()
    with _voice_demo_lock:
        if _voice_demo_cache and 0<=now-_voice_demo_cache['at']<3600:
            return jsonify({**_voice_demo_cache,'cached':True}),200,headers
        _voice_demo_attempts=[t for t in _voice_demo_attempts if now-t<3600]
        if _voice_demo_busy:return jsonify({'simulated':True,'error_code':'voice_test_busy'}),409,headers
        if len(_voice_demo_attempts)>=2 or (_voice_demo_attempts and now-_voice_demo_attempts[-1]<60):
            return jsonify({'simulated':True,'error_code':'voice_test_rate_limited'}),429,{**headers,'Retry-After':'60'}
        _voice_demo_attempts.append(now);_voice_demo_busy=True
    try:
        result=voice_demo_cloud()
        if result.get('status')!='ready' or result.get('http_status')!=200 or result.get('streaming_response_completed') is not True or not isinstance(result.get('text'),str) or not result['text'].strip():
            codes={'rate_limit_exceeded','subscription_sharing_usage_limit_exceeded','subscription_sharing_usage_unavailable','cloud_unavailable','authentication_error','missing_required_scopes'}
            code=result.get('error_code');code=code if code in codes else 'voice_test_incomplete_or_unavailable'
            return jsonify({'simulated':True,'error_code':code,'http_status':result.get('http_status')}),503,headers
        value={'simulated':True,'severity':'SIMULATED CRITICAL','text':'SIMULATED GPT explanation. '+result['text'].strip()[:600]+' This was a simulation. No actual charging problem is being reported.',
               'at':time.time(),'model':result.get('model'),'http_status':200,'streaming_response_completed':True,'metadata_warning':result.get('metadata_warning'),'cached':False}
        with _voice_demo_lock:_voice_demo_cache=value
        return jsonify(value),200,headers
    except Exception:return jsonify({'simulated':True,'error_code':'voice_test_transport_unavailable'}),503,headers
    finally:
        with _voice_demo_lock:_voice_demo_busy=False

_weather_v1_lock=threading.Lock()
_weather_v1_cached={'checked_at':0.0,'payload':{'status':'unavailable'}}

def _weather_v1_context(now):
    with _weather_v1_lock:
        if 0<=now-_weather_v1_cached['checked_at']<120:
            return dict(_weather_v1_cached['payload'])
    try:
        result=weather_context_v1.evaluate(now=now)
    except Exception:
        result={'status':'unavailable'}
    with _weather_v1_lock:
        _weather_v1_cached.update(checked_at=now,payload=result)
    return dict(result)

@bp.get('/api/v3/winter-intelligence')
def intelligence_api():
    now=time.time()
    if _runtime:
        with _runtime.lock:
            value=copy.deepcopy(_runtime.cache)
            latest=_runtime.ledger.state('cloud',{}) or {}
            answer=latest if latest.get('status')=='ready' else _runtime.ledger.state('cloud_last_success',{}) or {}
            quality=dict(value.get('quality',{}))
            if not fresh(quality.get('observed_at'),now):quality['fresh']=False
            if not _runtime.cloud_enabled:
                value['ai']=local_analysis_view(value.get('local_qwen'),getattr(_runtime,'current_car',None),quality,now)
            else:
                value['ai']=analysis_view(answer,getattr(_runtime,'current_car',None),getattr(_runtime,'current_board',{}).get('current',{}),quality,now,latest.get('status'))
            value['quality']=quality
    else:value={}
    value['repair_version']='ghost-intelligence-repair-1.3'
    value['worker_age_seconds']=now-value.get('generated_at',0)
    if value.get('worker_age_seconds',1e9)>90:
        value['quality']={'fresh':False,'reason':'Monitor unavailable or delayed'};value['forecast']=[]
        if value.get('ai'):value['ai'].update(speech_allowed=False,freshness='STALE')
    value['weather_insight']=_weather_v1_context(now) if value.get('quality',{}).get('fresh') else {'status':'unavailable'}
    return jsonify(value),200,{'Cache-Control':'private, no-store'}
@bp.post('/api/v3/winter-intelligence/refresh-analysis')
def refresh_analysis_api():
    headers={'Cache-Control':'private, no-store'}
    if request.headers.get('X-GHOST-Analysis')!='refresh' or request.headers.get('Sec-Fetch-Site')=='cross-site' or request.content_length is None or not 0<request.content_length<=1024 or request.get_json(silent=True)!={'refresh':True}:return jsonify({'status':'rejected'}),403,headers
    if _runtime and not _runtime.cloud_enabled:
        return jsonify({'status':'local_only','message':'The local Qwen briefing updates on its existing schedule; no cloud request was made.'}),200,headers
    if not _runtime or not fresh(_runtime.cache.get('generated_at'),time.time(),90) or not fresh((_runtime.cache.get('quality') or {}).get('observed_at'),time.time()):return jsonify({'status':'unavailable','reason':'Fresh telemetry required'}),409,headers
    with _runtime.lock:_runtime.ledger.save('cloud_refresh',time.time())
    return jsonify({'status':'requested','message':'Analysis requested; existing confirmation and rate limits apply.'}),202,headers

@bp.get('/winter-assets/<name>')
def asset(name):
    if name not in ('winter-intelligence.js','winter-intelligence.css','intelligence-repair.js'):return '',404
    return send_from_directory(ROOT/'web/static',name)

def init_app(app,path=None,start=True):
    from . import config
    app.register_blueprint(bp)
    if not start:return
    def loop():
        global _runtime
        try:_runtime=Runtime(path or config.DB_PATH,cloud_enabled=False)
        except Exception:return
        board={};fetched=0
        while True:
            try:
                now=time.time();rows=read_rows(_runtime.path,now);refetched=False
                source_changed=bool(rows) and (board.get('source_observed_at')!=rows[-1]['ts'] or str(board.get('source_car_id'))!=str(rows[-1]['car_id']))
                # Reuse the forecast between observations. Never run the existing
                # local forecast pipeline merely to animate a chart/countdown.
                if now-fetched>=60 or source_changed and now-fetched>=20:
                    fetched=now;refetched=True
                    try:
                        with urllib.request.urlopen('http://127.0.0.1:%s/api/v3/winter'%config.PORT,timeout=20) as r:
                            raw=r.read(2_000_001)
                        if len(raw)>2_000_000:raise ValueError()
                        board=json.loads(raw)
                    except Exception:pass  # Measured detection still runs without a forecast response.
                # A board is issued during the HTTP request, after the earlier
                # loop clock. Validate against completion time, not that old
                # clock; refresh the source snapshot to catch intervening rows.
                if refetched:rows=read_rows(_runtime.path,time.time())
                _runtime.cycle(board,rows,time.time())
            except Exception:pass  # API health marks the cached payload unavailable after 90 s.
            time.sleep(20)
    threading.Thread(target=loop,daemon=True,name='winter-measured-monitor').start()


def recent_findings():
    return (_runtime.cache.get('events',[]) if _runtime else [])
