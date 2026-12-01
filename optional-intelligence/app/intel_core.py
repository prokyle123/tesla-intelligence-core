"""GHOST Intelligence V1: independent read-only GHOST analysis and own historical journal."""
import json, math, os, re, sqlite3, statistics, time, urllib.request, urllib.error
from pathlib import Path
from datetime import datetime
import power_anomaly as ghost_power_v2  # GHOST-POWER-ANOMALY-V2

GHOST_DB = Path(os.environ.get('GHOST_SOURCE_DB', '/var/lib/ghost-tesla-ai/ghost_ai.sqlite3'))
OWN_DB = Path(os.environ.get('GHOST_INTEL_DB', '/var/lib/ghost-intelligence/intelligence.sqlite3'))
WINTER_API = 'http://127.0.0.1:8766/api/v3/winter'
LLM_API = 'http://127.0.0.1:8895/v1/chat/completions'
_QUALITY_CACHE = {'at':0,'data':[]}


def source():
    uri = f'file:{GHOST_DB}?mode=ro'
    conn = sqlite3.connect(uri, uri=True, timeout=3)
    conn.row_factory = sqlite3.Row
    conn.execute('PRAGMA query_only=ON')
    conn.execute('PRAGMA busy_timeout=2000')
    return conn


def own():
    OWN_DB.parent.mkdir(parents=True, exist_ok=True)
    conn = sqlite3.connect(str(OWN_DB), timeout=5)
    conn.row_factory = sqlite3.Row
    conn.execute('PRAGMA busy_timeout=3000')
    return conn


def init():
    with own() as c:
        c.executescript('''
          CREATE TABLE IF NOT EXISTS observations (
            bucket INTEGER PRIMARY KEY, ts REAL NOT NULL,
            soc REAL, pack_c REAL, outside_c REAL, inside_c REAL,
            speed_kmh REAL, heater INTEGER, climate INTEGER, precondition INTEGER,
            plugged INTEGER, shift TEXT);
          CREATE TABLE IF NOT EXISTS trip_memory (
            source_id INTEGER PRIMARY KEY, start_ts REAL, end_ts REAL,
            distance_km REAL, energy_kwh REAL, wh_mile REAL, soc_drop REAL,
            duration_min REAL, pack_delta_c REAL);
          CREATE TABLE IF NOT EXISTS model_memory (
            model_family TEXT NOT NULL, model_name TEXT NOT NULL,
            generation INTEGER NOT NULL, trained_at REAL,
            train_rows INTEGER, promoted INTEGER,
            PRIMARY KEY(model_family,model_name,generation));
          CREATE TABLE IF NOT EXISTS runs (
            id INTEGER PRIMARY KEY AUTOINCREMENT, ts REAL NOT NULL,
            status TEXT NOT NULL, details TEXT NOT NULL);
        ''')


def val(x):
    try:
        if x is None: return None
        f = float(x)
        return f if math.isfinite(f) else None
    except (TypeError, ValueError): return None


def f_round(x, n=1):
    f = val(x)
    return round(f, n) if f is not None else None


def bflag(x):
    if x is None: return None
    if isinstance(x, str):
        if x.lower().strip() in ('true','on','yes','1'): return 1
        if x.lower().strip() in ('false','off','no','0'): return 0
        return None
    return int(bool(x))


def cols(c, table):
    return {x[1] for x in c.execute(f'PRAGMA table_info("{table}")')}


def tables(c):
    return {x[0] for x in c.execute("SELECT name FROM sqlite_master WHERE type='table'")}


def get_rows(c, table, wanted, where='', args=(), order='rowid DESC', limit=80):
    names = cols(c,table)
    selected = [x for x in wanted if x in names]
    if not selected: return []
    wh = f' WHERE {where}' if where else ''
    return [dict(x) for x in c.execute(f'SELECT {", ".join(chr(34)+x+chr(34) for x in selected)} FROM "{table}"{wh} ORDER BY {order} LIMIT ?', (*args,limit))]


def safe_api(url, timeout=2):
    try:
        req = urllib.request.Request(url, headers={'User-Agent':'GHOST-Intelligence-V1','Accept':'application/json'})
        with urllib.request.urlopen(req, timeout=timeout) as r:
            return json.loads(r.read(500_000).decode('utf-8'))
    except (OSError, ValueError, json.JSONDecodeError): return None


def latest(c):
    names=['ts','state','shift_state','speed_kmh','battery_level','battery_temp_c','outside_temp_c','inside_temp_c','climate_on','preconditioning','battery_heater_on','plugged_in','charging_state','charge_input_kw','pack_power_kw','charger_power_kw','charger_voltage','charger_actual_current','charger_pilot_current','charge_current_request','pack_voltage_v','pack_current_a','battery_heater_no_power','not_enough_power_to_heat','module_temp_spread_c','module_temp_min_c','module_temp_max_c']
    results = get_rows(c, 'telemetry', names, order='ts DESC', limit=1)
    d = results[0] if results else {}
    ts = val(d.get('ts'))
    return {'sample_ts': ts, 'age_sec': round(max(0,time.time()-ts)) if ts else None,
        'pack_f':f_round((d['battery_temp_c']*1.8+32) if val(d.get('battery_temp_c')) is not None else None),
        'outside_f':f_round((d['outside_temp_c']*1.8+32) if val(d.get('outside_temp_c')) is not None else None),
        'cabin_f':f_round((d['inside_temp_c']*1.8+32) if val(d.get('inside_temp_c')) is not None else None),
        'soc':f_round(d.get('battery_level')), 'speed_kmh':f_round(d.get('speed_kmh')),
        'shift':d.get('shift_state'), 'state':d.get('state'),
        'climate_on':bflag(d.get('climate_on')), 'preconditioning':bflag(d.get('preconditioning')),
        'battery_heater_on':bflag(d.get('battery_heater_on')), 'plugged_in':bflag(d.get('plugged_in')),
        'charging_state':d.get('charging_state'), 'charge_input_kw':f_round(d.get('charge_input_kw'),2),
        'pack_power_kw':f_round(d.get('pack_power_kw'),2), '_raw':d}


def event_rows(c, limit=80):
    wanted=['id','event_type','start_ts','end_ts','duration_min','distance_km','energy_used_kwh','energy_remaining_delta_kwh','soc_change','pack_change_c','start_pack_c','end_pack_c','avg_outside_c','wh_per_mile','source_points']
    return get_rows(c,'vehicle_events',wanted,order='start_ts DESC',limit=limit)


def model_rows(c):
    result=[]
    ts=tables(c)
    for table,family in [('model_runs','specialist'),('event_model_runs','trip'),('neural_v4_runs','neural')]:
        if table not in ts: continue
        for r in get_rows(c,table,['model_name','generation','trained_at','rows_train','promoted','target'],order='rowid DESC',limit=100):
            r['family']=family; result.append(r)
    return result


def baseline(events):
    drives=[e for e in events if e.get('event_type')=='drive']
    vals=[]; distances=[]; records=[]
    for e in drives:
        dist=val(e.get('distance_km'))
        wh=val(e.get('wh_per_mile'))
        energy=val(e.get('energy_used_kwh'))
        if (wh is None or wh<=0) and dist and dist>1 and energy and energy>0:
            wh=energy*1000/(dist*.621371)
        if dist and dist>=2 and wh and 70<=wh<=1500:
            vals.append(wh);distances.append(dist*.621371)
            records.append((e,wh))
    median=statistics.median(vals) if len(vals)>=3 else None
    latest=records[0] if records else None
    return {'drive_count':len(drives),'efficiency_samples':len(vals),
      'median_wh_mile':f_round(median,0), 'median_miles':f_round(statistics.median(distances)) if distances else None,
      'recent_drive':({'start_ts':latest[0].get('start_ts'),'distance_mi':f_round(val(latest[0].get('distance_km'))*.621371) if val(latest[0].get('distance_km')) is not None else None,
      'wh_mile':f_round(latest[1],0),'soc_change':f_round(latest[0].get('soc_change')),
      'energy_kwh':f_round(latest[0].get('energy_used_kwh'),2)} if latest else None),
      'caution':'Driving conditions, route, speed, and HVAC are not controlled; comparisons are descriptive.'}


def evidence_flags(c):
    # Aggregate only direct Tesla flags; do not infer battery heating from cabin preconditioning.
    start=time.time()-30*86400
    x=c.execute('''SELECT COUNT(*) AS total,
       SUM(CASE WHEN climate_on=1 AND preconditioning=1 AND battery_heater_on=0 THEN 1 ELSE 0 END) AS cabin_only,
       SUM(CASE WHEN battery_heater_on=1 THEN 1 ELSE 0 END) AS heater_on
       FROM telemetry WHERE ts>=?''',(start,)).fetchone()
    return {'rows_30d':x['total'],'cabin_conditioning_without_heater':x['cabin_only'] or 0,'direct_heater_on':x['heater_on'] or 0}


def prediction_quality(c):
    if time.monotonic()-_QUALITY_CACHE['at'] < 600:
        return _QUALITY_CACHE['data']
    if 'prediction_audit' not in tables(c):return []
    names=cols(c,'prediction_audit')
    if not {'model_name','abs_error','predicted_at'} <= names:return []
    res=c.execute('''SELECT model_name,target_field,COUNT(*) AS n,AVG(abs_error) AS mae
       FROM prediction_audit WHERE abs_error IS NOT NULL AND predicted_at>=?
       GROUP BY model_name,target_field ORDER BY n DESC LIMIT 25''',(time.time()-30*86400,)).fetchall()
    units={'battery_temp_c':('°C','°F',1.8),'battery_level':('percentage points','percentage points',1.0),
           'usable_battery_level':('percentage points','percentage points',1.0),'est_range_km':('km','km',1.0)}
    result=[]
    for r in res:
        native,unit,factor=units.get(r['target_field'],('native units','native units',1.0))
        result.append({'model':r['model_name'],'evaluated':r['n'],'mae_native_units':f_round(r['mae'],3),
                       'mae':f_round(r['mae']*factor,3),'unit':unit,'native_unit':native})
    _QUALITY_CACHE.update(at=time.monotonic(),data=result)
    return result


def river3():
    # Explicit River 3 only. Never extrapolate RIVER 3 readings from DELTA or infer MQTT schema.
    config=Path('/etc/ghost-intelligence/river3.json')
    if not config.exists():
        return {'status':'UNMAPPED','message':'RIVER 3 source mapping needed; no DELTA data used.'}
    try:
        j=json.loads(config.read_text())
        path=j.get('path','')
        # Restrict read-only adaptor to GHOST local readiness API.
        if not isinstance(path,str) or not path.startswith('/api/') or '//' in path or '..' in path:
            return {'status':'UNMAPPED','message':'Unsupported River 3 API path.'}
        payload=safe_api('http://127.0.0.1:8766'+path)
        if not isinstance(payload,dict): return {'status':'OFFLINE','message':'Configured RIVER 3 source did not return JSON.'}
        names=j.get('fields',{})
        if not isinstance(names,dict):return {'status':'UNMAPPED','message':'Invalid field mapping.'}
        result={'status':'CONNECTED','message':'Read-only values from configured local GHOST endpoint.'}
        for dest in ('soc','input_w','output_w','temperature_c','ac_output_on'):
            dotted=names.get(dest)
            if not isinstance(dotted,str) or not dotted or len(dotted)>100:continue
            cur=payload
            for part in dotted.split('.'):
                if not isinstance(cur,dict):cur=None;break
                cur=cur.get(part)
            result[dest]=cur if isinstance(cur,(int,float,str,bool)) or cur is None else None
        return result
    except (OSError,ValueError,TypeError):return {'status':'ERROR','message':'RIVER 3 adaptor configuration unreadable.'}


def snapshot(include_history=True):
    with source() as c:
        current=latest(c)
        events=event_rows(c,limit=1800)
        runs=model_rows(c)
        quality=prediction_quality(c)
        evflags=evidence_flags(c)
    by_model={}
    for r in runs:
        key=(r.get('family'),r.get('model_name'))
        if key not in by_model:by_model[key]=r
    models=[{'family':r.get('family'), 'name':r.get('model_name'),'generation':r.get('generation'),
       'trained_at':r.get('trained_at'),'train_rows':r.get('rows_train'),
       'promoted_record':r.get('promoted')} for r in by_model.values()]
    charging_power=ghost_power_v2.observed_power(current['_raw'],current['age_sec'])
    t=current.copy();t.pop('_raw',None)
    winter=safe_api(WINTER_API,timeout=15)  # GHOST-WINTER-API-TIMEOUT-FIX-V1
    winter_summary={}
    if isinstance(winter,dict):
        winter_summary={'score':winter.get('score'),'right_now_score':(winter.get('now_score') or {}).get('score'),
          'next_departure_score':winter.get('score'),'status':winter.get('state') or winter.get('status'),
          'confidence':winter.get('confidence_label'), 'scenario_kind':winter.get('parked_scenario_kind'),
          'forecasts':[{'hours':f.get('hours'),'pack_f':f.get('pack_f'),'range_f':f.get('range_f'),
                        'mode':f.get('prediction_mode')} for f in winter.get('forecast',[]) if isinstance(f,dict)],
          'coldest': (winter.get('coldest') or {}).get('pack_f') if isinstance(winter.get('coldest'),dict) else None,
          'retention_k_per_hr': (winter.get('thermal') or {}).get('retention_k_per_hr'),
          'retention_samples':(winter.get('thermal') or {}).get('retention_samples')}
    recent=[]
    for e in events[:18]:
        recent.append({'type':e.get('event_type'),'start_ts':e.get('start_ts'),'duration_min':f_round(e.get('duration_min')),
            'distance_mi':f_round(val(e['distance_km'])*.621371) if val(e.get('distance_km')) is not None else None,
            'soc_change':f_round(e.get('soc_change')),'pack_change_f':f_round(val(e['pack_change_c'])*1.8) if val(e.get('pack_change_c')) is not None else None})
    base=baseline(events)
    observations=[]
    if t.get('age_sec') is None or t['age_sec']>600:
        observations.append({'severity':'watch','title':'Telemetry freshness','detail':'Latest Tesla reading is over ten minutes old; current interpretations may be stale.'})
    last_drive=base.get('recent_drive') or {}
    med=base.get('median_wh_mile');wh=last_drive.get('wh_mile')
    if (med and wh and base['efficiency_samples']>=15 and wh>1.35*med):
        observations.append({'severity':'watch','title':'Above-baseline trip energy','detail':f'Latest eligible trip used {wh:.0f} Wh/mi versus historical median {med:.0f} Wh/mi. Compare route, traffic, weather and HVAC before assigning a cause.'})
    if not winter_summary:
        observations.append({'severity':'watch','title':'Readiness API unavailable','detail':'Live winter-readiness JSON was not available for this request.'})
    observations.extend(ghost_power_v2.anomalies(current['_raw'],current,charging_power,base,winter))
    result={'generated_at':time.time(),'current':t,'charging_power':charging_power,'thermal':winter_summary,'trip_baseline':base,
        'events':recent,'models':models,'prediction_quality':quality,'evidence':evflags,
        'observations':observations, 'river3':river3()}
    if include_history:
        try:
            with own() as c:
                points=c.execute('SELECT ts,soc,pack_c,outside_c FROM observations ORDER BY bucket DESC LIMIT 288').fetchall()
                result['history']=[{'ts':x['ts'],'pack_f':f_round(x['pack_c']*1.8+32) if x['pack_c'] is not None else None,
                                     'outside_f':f_round(x['outside_c']*1.8+32) if x['outside_c'] is not None else None,
                                     'soc':x['soc']} for x in reversed(points)]
                count=c.execute('SELECT COUNT(*) FROM observations').fetchone()[0]
                trip_count=c.execute('SELECT COUNT(*) FROM trip_memory').fetchone()[0]
                result['learning']={'snapshot_count':count,'trip_memory_count':trip_count}
        except sqlite3.OperationalError:
            result['history']=[];result['learning']={'snapshot_count':0,'trip_memory_count':0}
    return result


def collect():
    init()
    with source() as c:
        cur=latest(c)
        # Process recent completed trip events; never alter original GHOST events.
        events=event_rows(c,limit=1500)
        runs=model_rows(c)
    raw=cur.pop('_raw')
    ts=cur.get('sample_ts');rows_added=0;trips_added=0;models_added=0
    with own() as o:
        if ts and time.time()-ts < 6*3600:
            r=o.execute('''INSERT OR IGNORE INTO observations
              (bucket,ts,soc,pack_c,outside_c,inside_c,speed_kmh,heater,climate,precondition,plugged,shift)
              VALUES (?,?,?,?,?,?,?,?,?,?,?,?)''',
              (int(ts//300),ts,val(raw.get('battery_level')),val(raw.get('battery_temp_c')),
              val(raw.get('outside_temp_c')),val(raw.get('inside_temp_c')),val(raw.get('speed_kmh')),
              bflag(raw.get('battery_heater_on')),bflag(raw.get('climate_on')),bflag(raw.get('preconditioning')),
              bflag(raw.get('plugged_in')),str(raw.get('shift_state') or '')[:4]))
            rows_added=r.rowcount
        for e in events:
            if e.get('event_type')!='drive' or e.get('id') is None:continue
            s=val(e.get('start_ts'));end=val(e.get('end_ts'))
            if s is None or end is None or end>s+48*3600: continue
            en=val(e.get('energy_used_kwh'));dis=val(e.get('distance_km'));wh=val(e.get('wh_per_mile'))
            if wh is None and en and dis and dis>1:wh=en*1000/(dis*.621371)
            r=o.execute('''INSERT OR IGNORE INTO trip_memory VALUES(?,?,?,?,?,?,?,?,?)''',
              (e['id'],s,end,dis,en,wh,val(e.get('soc_change')),val(e.get('duration_min')),val(e.get('pack_change_c'))))
            trips_added+=r.rowcount
        for r in runs:
            if r.get('generation') is None or not r.get('model_name'):continue
            cursor=o.execute('''INSERT OR IGNORE INTO model_memory VALUES(?,?,?,?,?,?)''',
              (r.get('family'),str(r.get('model_name')),int(r['generation']),val(r.get('trained_at')),
               r.get('rows_train'),bflag(r.get('promoted'))))
            models_added+=cursor.rowcount
        o.execute('INSERT INTO runs(ts,status,details) VALUES (?,?,?)',
                  (time.time(),'ok',f'new_snapshots={rows_added} new_trips={trips_added} new_model_runs={models_added}'))
        o.execute('DELETE FROM runs WHERE id NOT IN (SELECT id FROM runs ORDER BY id DESC LIMIT 1000)')
    return {'snapshot_added':rows_added,'trips_added':trips_added,'models_added':models_added,'source_age_sec':cur.get('age_sec')}


def deterministic_answer(question, report):
    q=question.lower()
    c=report['current']; t=report['trip_baseline']; th=report['thermal']; ef=report['evidence']; rv=report['river3']
    if any(s in q for s in ('watt','how much power','charging power','charge power','charging rate','charge rate','charger power','voltage','amperage','amp draw','amps charging')) and not any(s in q for s in ('river 3','river3','ecoflow')):
        return ghost_power_v2.describe_power(report['charging_power'])
    if any(s in q for s in ('anomal','unusual','abnormal','warning','anything wrong','issue','problem','alert')):
        return ghost_power_v2.describe_anomalies(report.get('observations',[]))
    if any(w in q for w in ['river','ecoflow','power station']):
        if rv.get('status')!='CONNECTED':
            return 'RIVER 3 integration is reserved, but the precise read-only GHOST telemetry endpoint has not been mapped yet. No DELTA 3 Max readings are included. Configure the RIVER 3 mapping after inspecting the existing API source.'
        return f"RIVER 3 source: CONNECTED. SOC: {rv.get('soc','unknown')}%; input: {rv.get('input_w','unknown')} W; output: {rv.get('output_w','unknown')} W. These are reported telemetry fields, not estimates."
    if any(w in q for w in ['model','neural','training','generation','promot']):
        leaders=report['models'][:9]
        parts=[f"{m['name']} generation {m['generation']} ({m['train_rows'] or '?'} training rows; latest run promoted flag {m.get('promoted_record')})" for m in leaders]
        return 'Latest recorded training runs: '+ '; '.join(parts) + '. A run\'s promoted flag does not by itself prove what is serving predictions.' if parts else 'No readable model run history was found.'
    if any(w in q for w in ['drive','trip','commute','wh/mi','energy use']):
        recent=t.get('recent_drive')
        if not recent:return 'No eligible completed drive with usable efficiency evidence was found.'
        return (f"Latest eligible completed drive: {recent.get('distance_mi')} miles, {recent.get('wh_mile')} Wh/mile, "
            f"{recent.get('energy_kwh')} kWh recorded. Historical median: {t.get('median_wh_mile')} Wh/mile "
            f"from {t.get('efficiency_samples')} usable drives. Route, speed, traffic and HVAC were not controlled, so differences are descriptive, not causal.")
    if any(w in q for w in ['hvac','heater','precondition','a/c','ac ','cabin']):
        return (f"Direct heater sensor: {c.get('battery_heater_on')}; cabin climate: {c.get('climate_on')}; "
             f"Tesla preconditioning flag: {c.get('preconditioning')}. During the last 30 days, "
             f"{ef['cabin_conditioning_without_heater']} records showed conditioning+climate ON with direct heater OFF. "
             'GHOST must never interpret preconditioning alone as verified battery heating.')
    if any(w in q for w in ['range','forecast','temperature','pack','winter','readiness']):
        fc=th.get('forecasts',[])
        forecasts=', '.join(f"{x.get('hours')}h: {x.get('pack_f')}°F (range {x.get('range_f') or 'not calibrated'})" for x in fc)
        return (f"Current pack: {c.get('pack_f')}°F; outside: {c.get('outside_f')}°F. "
                f"Measured Right Now readiness: {th.get('right_now_score','unknown')} / 100; projected Next Departure readiness: {th.get('next_departure_score','unknown')} / 100; scenario: {th.get('scenario_kind','unknown')}. "
                f"Forecasts: {forecasts}. Missing ranges must not be invented.")
    return (f"GHOST currently reports pack {c.get('pack_f')}°F, SOC {c.get('soc')}%, "
            f"measured Right Now readiness {th.get('right_now_score','unknown')}, Next Departure projection {th.get('next_departure_score','unknown')}, and {t.get('drive_count')} recorded drives in the analyzed event window. "
            'Ask about trips, HVAC, models, winter forecasts, or RIVER 3 for a specific evidence-based breakdown.')


_HOURS_WORDS = {'one':1,'two':2,'three':3,'four':4,'five':5,'six':6,
                'seven':7,'eight':8,'nine':9,'ten':10,'eleven':11,'twelve':12}
_HOURS_AGO = re.compile(r'\b(?P<hours>\d{1,2}|one|two|three|four|five|six|seven|eight|nine|ten|eleven|twelve)\s*(?:hours?|hrs?)\s+ago\b', re.I)


def historical_pack_request(question):
    """Recognize direct past pack-temperature questions, not questions about causes."""
    q=question.lower()
    if not re.search(r'\b(?:battery|pack)\b',q) or not re.search(r'\b(?:temperature|temp|degrees|reading)\b',q):
        return None
    if re.search(r'\b(?:why|cause|reason|predict|forecast)\b',q):
        return None
    match=_HOURS_AGO.search(q)
    if not match:return None
    raw=match.group('hours')
    hours=_HOURS_WORDS.get(raw.lower()) if not raw.isdigit() else int(raw)
    return hours if hours is not None and 1<=hours<=48 else None


def historical_pack_answer(hours, clock=None):
    """Find a real recorded point near the requested clock time, without interpolating."""
    now=time.time() if clock is None else float(clock)
    desired=now-hours*3600
    window=30*60
    try:
        c=source()
        try:
            names=cols(c,'telemetry')
            if not {'ts','battery_temp_c'}.issubset(names):
                return 'GHOST cannot verify historical battery temperature from the available telemetry fields.'
            # If the source holds multiple cars, limit the lookup to the latest vehicle.
            vehicle_col=next((s for s in ('car_id','vehicle_id') if s in names),None)
            where='ts BETWEEN ? AND ? AND battery_temp_c IS NOT NULL'
            args=[desired-window,desired+window]
            if vehicle_col:
                latest_vehicle=c.execute(f'SELECT "{vehicle_col}" FROM telemetry ORDER BY ts DESC LIMIT 1').fetchone()
                if latest_vehicle and latest_vehicle[0] is not None:
                    where+=f' AND "{vehicle_col}" = ?'
                    args.append(latest_vehicle[0])
            sample=c.execute('SELECT ts,battery_temp_c FROM telemetry WHERE '+where+
                             ' ORDER BY ABS(ts - ?) LIMIT 1',(*args,desired)).fetchone()
        finally:c.close()
    except (sqlite3.Error,OSError):
        return 'GHOST could not read the historical Tesla temperature right now. No value was estimated.'
    if not sample:
        return (f'GHOST has no verified battery-temperature reading within 30 minutes of '
                f'{hours} hour{"s" if hours!=1 else ""} ago. No temperature was estimated.')
    ts=val(sample['ts']);temp=val(sample['battery_temp_c'])
    if ts is None or temp is None or not -50<=temp<=110:
        return 'The nearby historical battery-temperature value was invalid, so GHOST did not use it.'
    stamp=datetime.fromtimestamp(ts).strftime('%b %d, %I:%M %p').replace(', 0',', ')
    actual_hours=(now-ts)/3600
    return (f'The battery pack was {temp*1.8+32:.1f}°F at {stamp} local time '
            f'({actual_hours:.1f} hours ago). That is a recorded Tesla reading, not a prediction.')


def ask(question, want_llm=True):
    if not isinstance(question,str) or not question.strip() or len(question)>350:
        raise ValueError('Question must contain 1–350 characters.')
    requested_hours=historical_pack_request(question)
    if requested_hours is not None:
        return {'mode':'verified_history','answer':historical_pack_answer(requested_hours),
                'source':'read-only timestamped Tesla battery-temperature history'}
    r=snapshot(include_history=False)
    evidence=deterministic_answer(question,r)
    from briefing_v3 import question_context  # GHOST-INTELLIGENCE-V3
    enriched_evidence=question_context(question,r,evidence)
    if not want_llm:return {'mode':'verified_rules','answer':evidence,'source':'read-only GHOST SQLite and winter JSON'}
    health=safe_api('http://127.0.0.1:8895/health',timeout=3)
    if not health or health.get('status')!='ok':
        return {'mode':'verified_rules','answer':evidence,'source':'read-only GHOST SQLite and winter JSON',
                'llm_status':'local language model not running; verified fallback is active'}
    system=('You are GHOST, a calm, clear Tesla data analyst. Answer the exact question conversationally in '
        'one to three short sentences, usually under 55 words. Lead with the useful answer, not raw telemetry lists. '
        'Use ONLY the supplied verified evidence. If it cannot answer the question, say so plainly. '
        'Never invent measurements, diagnoses, causes, confidence, ranges, hardware behavior, or safety guarantees. '
        'Keep Right Now and Next Departure separate. Do not infer battery heating from cabin HVAC. '
        'Do not confuse charging input with battery-pack electrical flow. RIVER 3 only, never DELTA. /no_think')
    # The 4B model processes input slowly on this busy Pi. Evidence is authoritative;
    # a bounded supplementary context avoids spending minutes on duplicate JSON.
    prefix='TRUSTED ANSWER: '+evidence
    supporting=enriched_evidence.removeprefix(prefix).strip()[:1000]
    prompt=f'QUESTION: {question}\nVERIFIED ANSWER: {evidence}'
    if supporting:prompt+='\nSUPPLEMENTARY VERIFIED CONTEXT: '+supporting
    payload={'messages':[{'role':'system','content':system},{'role':'user','content':prompt}],
             'temperature':0.1,'max_tokens':140,'stream':False,'chat_template_kwargs':{'enable_thinking':False}}
    try:
        req=urllib.request.Request(LLM_API,data=json.dumps(payload).encode(),headers={'Content-Type':'application/json'})
        with urllib.request.urlopen(req,timeout=300) as reply:out=json.loads(reply.read(150000))
        content=out['choices'][0]['message']['content']
        if not isinstance(content,str) or not content.strip():raise ValueError('empty generation')
        return {'mode':'local_qwen','answer':content.strip(),'verified_evidence':evidence,
                'source':'read-only GHOST facts with local-model wording'}
    except (OSError,KeyError,ValueError,IndexError,TypeError):
        return {'mode':'verified_rules','answer':evidence,
                'llm_status':'The local narrative did not finish. Verified facts were returned instead.'}


def safety_probe():
    details={'source_db_exists':GHOST_DB.exists(),'source_db':str(GHOST_DB),
             'source_readable':False,'telemetry_fields':[], 'river3':'UNMAPPED','live_winter_api':False}
    if GHOST_DB.exists():
        try:
            with source() as c:
                details['source_readable']=True
                details['telemetry_fields']=sorted(cols(c,'telemetry') & {'ts','battery_temp_c','battery_level','climate_on','battery_heater_on','preconditioning'})
                details['table_count']=len(tables(c))
        except sqlite3.Error as e:details['error']=str(e)
    w=safe_api(WINTER_API)
    details['live_winter_api']=isinstance(w,dict) and ('forecast' in w)
    return details
