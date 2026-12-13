from __future__ import annotations

import json, math, time, urllib.parse, urllib.request
from datetime import datetime, timezone
from . import config, db
from . import thermal_calibration, thermal_outcomes, thermal_ranges, thermal_trajectory
from .readiness import current_readiness
from .event_engine import learned_dynamics, recent_events


def _f(v):
    try:
        x=float(v); return x if math.isfinite(x) else None
    except Exception: return None


def _observed_flag(value):
    return None if value not in (0,1) else bool(value)


def _c2f(c): return None if c is None else c*9/5+32

def _clamp(x,a,b): return max(a,min(b,x))


def _raw(root):
    try:
        j=json.loads(root or '{}')
        return j if isinstance(j,dict) else {}
    except Exception:return {}


def _gps(raw_json):
    j=_raw(raw_json)
    roots=[j, j.get('state',{}) if isinstance(j,dict) else {}]
    for root in roots:
        if not isinstance(root,dict):continue
        d=root.get('drive_state',{})
        if not isinstance(d,dict):continue
        lat=_f(d.get('latitude') or d.get('native_latitude')); lon=_f(d.get('longitude') or d.get('native_longitude'))
        if lat is not None and lon is not None:return lat,lon
    return None,None


def _cabin_target_f(raw_json):
    j=_raw(raw_json)
    roots=[j,j.get('state',{}) if isinstance(j,dict) else {}]
    for root in roots:
        if not isinstance(root,dict):continue
        c=root.get('climate_state',{})
        if not isinstance(c,dict):continue
        for k in ('driver_temp_setting','passenger_temp_setting'):
            if c.get(k) is not None:
                v=_f(c[k])
                if v is not None:return round(_c2f(v),1)
    return None


def _weather(lat,lon,now):
    """Optional cloud weather source. No coordinates are returned to the browser."""
    enabled=config.get_bool('WEATHER_ENABLED',True)
    cache_mins=max(5,config.get_int('WEATHER_CACHE_MINUTES',30))
    # GHOST location-aware cache v1: no exact coordinates stored in the response.
    import hashlib, math
    cached=db.get_state('winter_weather',{}) or {}
    last_attempt = _f(cached.get('attempted_at', cached.get('fetched_at'))) or 0
    lat, lon = _f(lat), _f(lon)
    def fallback(status):
        return {'status':status, 'source':'ambient fallback', 'fetched_at':None,
                'attempted_at':last_attempt,'hours':[]}
    if (not enabled or lat is None or lon is None or not math.isfinite(lat) or not math.isfinite(lon)
            or not -90 <= lat <= 90 or not -180 <= lon <= 180 or (lat==0 and lon==0)):
        out=fallback('disabled' if not enabled else 'location_unavailable')
        if cached.get('hours'): db.set_state('winter_weather',out)
        return {k:v for k,v in out.items() if k!='_location_key'}
    # Coarse weather cells (~5.5 km north/south). Request coordinates are rounded
    # to 0.01 degrees, enough for weather, without exposing exact vehicle GPS.
    cell=f'{round(lat/0.05)}:{round(lon/0.05)}'
    location_key=hashlib.sha256(('ghost-weather-cell-v1:'+cell).encode()).hexdigest()
    same=cached.get('_location_key')==location_key
    fetched_at = _f(cached.get('fetched_at'))
    has_current_weather = same and fetched_at is not None and 0 <= now - fetched_at <= 3 * 3600
    elapsed=now-last_attempt
    if same and 0 <= elapsed < cache_mins*60:
        return {k:v for k,v in (cached if has_current_weather or not cached.get('hours') else {**cached,'status':'stale','hours':[]}).items() if k!='_location_key'}
    if not same and 0 <= elapsed < 300:
        out=fallback('location_refresh_pending')
        if cached.get('hours'): db.set_state('winter_weather',out)
        return {k:v for k,v in out.items() if k!='_location_key'}
    if not same:
        cached={}
    request_started = time.monotonic()
    try:
        q=urllib.parse.urlencode({
            'latitude':round(lat,2),'longitude':round(lon,2),
            'hourly':'temperature_2m,weather_code,precipitation_probability,wind_speed_10m,wind_gusts_10m','temperature_unit':'fahrenheit','wind_speed_unit':'mph',
            'forecast_days':2,'timeformat':'unixtime','timezone':'auto'
        })
        url='https://api.open-meteo.com/v1/forecast?'+q
        req=urllib.request.Request(url,headers={'User-Agent':'GHOST-Tesla-AI/0.3.4'})
        with urllib.request.urlopen(req,timeout=8) as r:
            payload=json.loads(r.read().decode('utf-8'))
        times=payload.get('hourly',{}).get('time',[]) or []
        temps=payload.get('hourly',{}).get('temperature_2m',[]) or []
        codes=payload.get('hourly',{}).get('weather_code',[]) or []
        precip=payload.get('hourly',{}).get('precipitation_probability',[]) or []
        winds=payload.get('hourly',{}).get('wind_speed_10m',[]) or []
        gusts=payload.get('hourly',{}).get('wind_gusts_10m',[]) or []
        hours=[]
        for i,(ts,t) in enumerate(zip(times,temps)):
            try:
                ts=float(ts); t=float(t)
            except Exception:continue
            if ts >= now-3600 and ts <= now+48*3600:
                def opt(values):
                    try:
                        v=values[i];return None if v is None else float(v)
                    except (IndexError,ValueError,TypeError):return None
                hours.append({'ts':ts,'temp_f':round(t,1),'weather_code':opt(codes),
                              'precip_probability':opt(precip),'wind_mph':opt(winds),'gust_mph':opt(gusts)})
        if not hours:
            raise ValueError('No hourly weather for forecast window')
        fetched_at = now + (time.monotonic() - request_started)
        out={'status':'ready','source':'Open-Meteo hourly','fetched_at':fetched_at,
             'attempted_at':now,'hours':hours,'_location_key':location_key}
        db.set_state('winter_weather',out)
        return {k:v for k,v in out.items() if k!='_location_key'}
    except Exception as e:
        available = [row for row in cached.get('hours', []) if row['ts'] >= now - 3600]
        if has_current_weather and available:
            out = {**cached, 'status': 'cached', 'error': type(e).__name__,
                   'attempted_at': now, 'hours': available}
        else:
            out = {'status': 'error', 'source': 'ambient fallback', 'fetched_at': None,
                   'attempted_at': now, 'error': type(e).__name__, 'hours': [], '_location_key':location_key}
        db.set_state('winter_weather',out)
        return {k:v for k,v in out.items() if k!='_location_key'}


# GHOST-WEATHER-STRIP-V1: purely presentational weather data, no forecasting changes.
def _ghost_weather_at(weather,now,offset):
    hours=weather.get('hours') or []
    target=float(now)+float(offset)*3600.0
    possible=[x for x in hours if isinstance(x,dict) and x.get('ts') is not None]
    nearest=min(possible,key=lambda x:abs(float(x['ts'])-target),default=None)
    if nearest is None or abs(float(nearest['ts'])-target)>5400:
        return {'hours':offset,'target_ts':target,'temp_f':None,'weather_code':None,
                'precip_probability':None,'wind_mph':None,'gust_mph':None,'status':'unavailable'}
    return {'hours':offset,'target_ts':target,'temp_f':_f(nearest.get('temp_f')),
            'weather_code':_f(nearest.get('weather_code')),
            'precip_probability':_f(nearest.get('precip_probability')),
            'wind_mph':_f(nearest.get('wind_mph')),'gust_mph':_f(nearest.get('gust_mph')),'status':weather.get('status','unknown')}

def _thermal_history(car_id,now):
    with db.connect() as con:
        rows=con.execute('''SELECT ts,battery_temp_c,inside_temp_c,outside_temp_c FROM telemetry
                            WHERE car_id=? AND ts>=? ORDER BY ts''',(car_id,now-24*3600)).fetchall()
    if not rows:return []
    step=max(1,math.ceil(len(rows)/240)); sample=list(rows[::step])
    if sample[-1]['ts']!=rows[-1]['ts']:sample.append(rows[-1])
    return [{'ts':float(r['ts']),'pack_f':_c2f(_f(r['battery_temp_c'])),'cabin_f':_c2f(_f(r['inside_temp_c'])),'outside_f':_c2f(_f(r['outside_temp_c']))} for r in sample]



def _verified_stationary_heater(row):
    """A stationary heater session must have direct heater-on evidence.

    Tesla preconditioning alone may mean cabin cooling/heating; it is not
    proof that the battery heater is running. Driving is not stationary warm-up.
    """
    if not bool(row['battery_heater_on']):
        return False
    if str(row['state'] or '').lower() == 'driving':
        return False
    if str(row['shift_state'] or '').upper() in {'D', 'R', 'N'}:
        return False
    speed = _f(row['speed_kmh'])
    return not (speed is not None and speed > 2.0)


def _live_warmup(car_id, latest, now):
    """Small, transparent live warm-up summary from recent raw telemetry."""
    latest_ts=_f(latest['ts']) or now
    current_pack_c=_f(latest['battery_temp_c'])
    active=_verified_stationary_heater(latest)

    with db.connect() as con:
        rows=con.execute(
            """SELECT ts,battery_temp_c,battery_heater_on,preconditioning,state,shift_state,speed_kmh,charge_input_kw,pack_power_kw
               FROM telemetry
               WHERE car_id=? AND ts>=? AND ts<=?
               ORDER BY ts""",
            (car_id,latest_ts-2*3600,latest_ts)
        ).fetchall()
        old20=con.execute(
            """SELECT ts,battery_temp_c FROM telemetry
               WHERE car_id=? AND ts<=? AND battery_temp_c IS NOT NULL
               ORDER BY ts DESC LIMIT 1""",
            (car_id,latest_ts-20*60)
        ).fetchone()

    move20=None
    rate=None
    sample_minutes=None
    if old20 and current_pack_c is not None and old20['battery_temp_c'] is not None:
        old_ts=_f(old20['ts'])
        old_pack_c=_f(old20['battery_temp_c'])
        if old_ts is not None and old_pack_c is not None:
            mins=max(0.0,(latest_ts-old_ts)/60.0)
            if 5 <= mins <= 45:
                move20=(current_pack_c-old_pack_c)*1.8
                sample_minutes=mins
                rate=move20/(mins/60.0)

    started_at=None
    elapsed_sec=None
    start_pack_f=None
    if active and rows:
        active_rows=[]
        prev_ts=latest_ts
        for r in reversed(rows):
            ts=_f(r['ts'])
            if ts is None:
                continue
            row_active=_verified_stationary_heater(r)
            if not row_active or prev_ts-ts > 10*60:
                break
            active_rows.append(r)
            prev_ts=ts
        if active_rows:
            first=active_rows[-1]
            started_at=_f(first['ts'])
            elapsed_sec=None if started_at is None else max(0.0,latest_ts-started_at)
            start_pack_f=_c2f(_f(first['battery_temp_c']))

    return {
        'active':active,
        'started_at':started_at,
        'elapsed_sec':elapsed_sec,
        'start_pack_f':start_pack_f,
        'pack_f':_c2f(current_pack_c),
        'move_20m_f':None if move20 is None else round(move20,1),
        'heat_rate_f_per_hr':None if rate is None else round(rate,1),
        'rate_window_min':None if sample_minutes is None else round(sample_minutes,1),
        'wall_kw':_f(latest['charge_input_kw']),
        'pack_kw':_f(latest['pack_power_kw']),
    }

def _timeline(now):
    events=recent_events(40); out=[]
    for e in events:
        if float(e.get('end_ts') or 0) < now-36*3600:continue
        typ=e.get('event_type'); pc=_f(e.get('pack_change_c')); sc=_f(e.get('soc_change')); dur=_f(e.get('duration_min'))
        if typ=='charge':
            text=f"Level 1 charging session: {sc:+.1f}% SOC" if sc is not None else 'Level 1 charging session recorded.'
            kind='charge'
        elif typ=='drive':
            mi=_f(e.get('distance_km')); mi=None if mi is None else mi*.621371
            text=f"Drive completed: {mi:.1f} mi" if mi is not None else 'Drive completed.'; kind='drive'
        elif pc is not None and abs(pc*1.8)>=2:
            text=f"Pack temperature moved {pc*1.8:+.1f}°F over {dur:.0f} min" if dur is not None else f"Pack temperature moved {pc*1.8:+.1f}°F"
            kind='thermal'
        else:continue
        out.append({'ts':float(e.get('end_ts') or e.get('start_ts')),'type':kind,'text':text})
        if len(out)>=10:break
    return out


def build_winter_board(now=None, *, record=False):
    now=float(now or time.time()); db.init_db()
    with db.connect() as con:
        latest=con.execute('SELECT * FROM telemetry WHERE ts<=? ORDER BY ts DESC LIMIT 1',(now,)).fetchone()
    if not latest:
        return {'status':'WAITING','state':'WAITING','score':None,'score_available':False,
                'confidence_label':'UNAVAILABLE','generated_at':now,'forecast':[],
                'action':'Waiting for Tesla telemetry.','message':'Waiting for Tesla telemetry.'}

    raw=latest['raw_json']; lat,lon=_gps(raw)
    weather=_weather(lat,lon,now)
    trajectory, outcomes = thermal_outcomes.select(latest, now, weather.get('hours', []))
    ready=current_readiness(now, latest=latest, trajectory=trajectory, thermal_history=outcomes)
    cur_pack=_c2f(_f(latest['battery_temp_c'])); cur_out=_c2f(_f(latest['outside_temp_c'])); cur_cabin=_c2f(_f(latest['inside_temp_c']))
    k, nk = trajectory.retention_rate, trajectory.retention_samples
    scenario = trajectory.scenario
    parked_scenario = trajectory.model != 'unavailable'
    all_future = [trajectory.card(hour) for hour in range(1, 13)]
    f1, f3, f6 = (all_future[index] for index in (0, 2, 5))
    valid = [card for card in all_future if card['pack_f'] is not None]
    # With piecewise-constant air temperature the minimum lies on one of
    # the integration boundaries. Include the issue observation.
    cold = min((trajectory.card(step/4) for step in range(49)),
               key=lambda card: trajectory.project(card['target_ts'])[0]) if valid else trajectory.card(12)
    if not valid:
        cold['target_ts'] = None
    cards = {'h1': f1, 'h3': f3, 'h6': f6, 'coldest12': cold}
    for label, card in cards.items():
        thermal_outcomes.planning_range(outcomes, card, label, trajectory, latest)
    calibration = thermal_calibration.vehicle_status(latest['car_id'], now)
    for label, card in cards.items():
        if (thermal_ranges.supports_window(trajectory, latest, card, label)
                and thermal_outcomes.coverage_supported(outcomes, card, label)):
            if label == 'coldest12':
                thermal_calibration.apply_ranges([], card, calibration, latest['car_id'], scenario, parked_scenario, now)
            else:
                thermal_calibration.apply_ranges([card], {}, calibration, latest['car_id'], scenario, parked_scenario, now)
    learning = thermal_outcomes.summary(outcomes, trajectory.generation, now)
    if trajectory.level1_selection is not None:
        learning['level1_selection'] = trajectory.level1_selection
        cold['charging_model']['candidate_coldest_12h_f'] = None
        for label, card in cards.items():
            candidate = thermal_ranges.charging_card(trajectory, card, label)
            if candidate is None:
                continue
            model = card['charging_model']
            if label == 'coldest12':
                model.update(candidate_coldest_12h_f=candidate['pack_f'],
                             candidate_coldest_12h_ts=candidate['target_ts'],
                             candidate_coldest_12h_outside_f=candidate['outside_f'])
            thermal_outcomes.planning_range(outcomes, candidate, label, trajectory, latest, candidate=True)
            if ((card['range_calibrated'] or candidate.get('range_f') is None)
                    and candidate['generation'] == card['generation']
                    and candidate['pack_f'] == card['pack_f'] and candidate['target_ts'] == card['target_ts']):
                candidate.update(range_f=card['range_f'], range_evidence=card['range_evidence'])
            model.update(range_f=candidate.get('range_f'), range_evidence=candidate.get('range_evidence'))
    # GHOST_MOBILE_GOVERNANCE_V1: exact horizon only, after legacy range logic.
    from . import mobile_governance
    mobile_governance.decorate(cards, trajectory, latest, now, cold.get("pack_f"))
    if record:
        audits = dict(cards)
        if trajectory.level1_fit is not None:
            audits['h12'] = all_future[-1]
        departure_ts = ready.get('departure_ts')
        if departure_ts is not None and now < departure_ts <= now + thermal_trajectory.HORIZON:
            departure = trajectory.card((departure_ts-now)/3600)
            departure.update(range_f=ready['departure_pack_range_f'],
                             range_evidence=ready['departure_pack_range_evidence'])
            audits['departure'] = departure
        learning['recorder'] = thermal_outcomes.record(latest, trajectory, audits, weather)

    # GHOST SHARED SCALE v1: current vehicle and next-departure score use the
    # exact same numeric kernel. Only the input time differs. The minimum pack
    # over the 12h outlook is still shown below as a separate advisory.
    min_pack=cold['pack_f']
    arrival=_f(ready.get('predicted_arrival_soc'))
    dep_soc=_f(ready.get('predicted_departure_soc'))
    dep_pack=_f(ready.get('predicted_departure_pack_f'))
    target=_f(ready.get('charge_target_soc')) or 80
    evidence=_f(ready.get('confidence')) or 0
    from .winter_shared_score_v1 import score_projected
    projected=score_projected(dep_soc,dep_pack,_f(ready.get('predicted_departure_outside_f')),dict(latest))

    # v0.8.28.3 rich readiness context
    actual_a=_f(latest['charger_actual_current'])
    request_a=_f(latest['charge_current_request'])
    pilot_a=_f(latest['charger_pilot_current'])
    request_gap=_f(latest['charge_request_gap_a'])
    charge_util=_f(latest['charge_utilization'])
    charge_limit=_f(latest['charge_limit_soc'])
    minutes_full=_f(latest['minutes_to_full_charge'])
    not_enough_heat=bool(latest['not_enough_power_to_heat']) if latest['not_enough_power_to_heat'] is not None else False
    heater_no_power=bool(latest['battery_heater_no_power']) if latest['battery_heater_no_power'] is not None else False
    defrost_mode=_f(latest['defrost_mode'])
    aux_load=_f(latest['thermal_aux_load'])
    driver_set_c=_f(latest['driver_temp_setting_c'])
    module_min_f=_c2f(_f(latest['module_temp_min_c']))
    module_max_f=_c2f(_f(latest['module_temp_max_c']))
    module_spread_f=None if module_min_f is None or module_max_f is None else max(0.0,module_max_f-module_min_f)

    rich_penalties=[]
    if not_enough_heat:
        rich_penalties.append({'key':'heat_power_limit','points':4.0,'reason':'Vehicle reports not enough AC power to heat while charging.'})
    if heater_no_power:
        rich_penalties.append({'key':'heater_no_power','points':3.0,'reason':'Battery heater is requested but reports no available power.'})
    if bool(latest['plugged_in']) and str(latest['charging_state'] or '').lower()=='charging':
        if charge_util is not None and charge_util < .70:
            rich_penalties.append({'key':'charge_utilization','points':2.0,'reason':f'Only {charge_util*100:.0f}% of pilot current is reaching the charger.'})
        elif request_gap is not None and request_gap > 2.0:
            rich_penalties.append({'key':'charge_current_gap','points':1.5,'reason':f'Actual charge current trails the vehicle request by {request_gap:.1f} A.'})
    if module_spread_f is not None:
        if module_spread_f > 12:
            rich_penalties.append({'key':'module_balance','points':3.0,'reason':f'Module temperature spread is wide at {module_spread_f:.1f}°F.'})
        elif module_spread_f > 6:
            rich_penalties.append({'key':'module_balance','points':1.0,'reason':f'Module temperature spread is elevated at {module_spread_f:.1f}°F.'})
    rich_penalty=min(8.0,sum(float(x['points']) for x in rich_penalties))

    # Same 55/35/10 kernel as measured-only Right Now. No double subtraction
    # for old rich penalties, route consumption or evidence confidence.
    if projected.get('available'):
        score_breakdown=projected['score_breakdown']
        score_parts=score_breakdown['components']
        score_unrounded=float(score_breakdown['score_unrounded'])
        score=int(round(score_unrounded))
        # Preserve integer API, but never round across a classification boundary.
        if score_unrounded < 75 <= score: score=74
        if score_unrounded < 55 <= score: score=54
        # The shared measured/projected kernel owns cold-pack status overrides.
        state=str(projected.get('state') or 'WATCH')
        if state=='READY': headline='WINTER READY FOR DEPARTURE'
        elif state=='WATCH': headline='WINTER WATCH FOR DEPARTURE'
        else: headline='DEPARTURE ACTION RECOMMENDED'
    else:
        score_parts=[]
        score_unrounded=None
        score=None
        state='LEARNING';headline='DEPARTURE READINESS UNAVAILABLE'
        score_breakdown={'max_score':100.0,'base_score_unrounded':None,
            'rich_context_penalty':None,'score_unrounded':None,'total_penalty':None,
            'components':[],'active_penalties':[],'execution_penalties':[],
            'human_penalties':[],'human_checks':[]}

    target_pack=float(config.READINESS_TARGET_PACK_F)
    dep_pack=_f(ready.get('predicted_departure_pack_f'))
    heater=bool(latest['battery_heater_on']) if latest['battery_heater_on'] is not None else None
    if heater:action='Battery heater is active.'
    elif ready.get('suggested_precondition_start_ts'):action=f"Warm-up recommended near {time.strftime('%-I:%M %p',time.localtime(ready['suggested_precondition_start_ts']))}."
    elif dep_pack is not None and dep_pack>=target_pack:action='No battery warm-up is needed.'
    elif min_pack is not None and min_pack>=target_pack:action='No battery warm-up is expected to be needed.'
    else:action='Pack may be below the preferred warm target; continue monitoring.'

    if not projected.get('available'):
        if trajectory.model == 'unavailable':
            action=trajectory.source
        elif ready.get('departure_ts') is None:
            action='A departure time is required for a readiness forecast.'
        elif not now < ready['departure_ts'] <= now+thermal_trajectory.HORIZON:
            action='The next departure is outside the supported 36-hour thermal forecast window.'
        else:
            action=projected['reason']
    # v0.8.28.3 live execution override
    if projected.get('available') and not_enough_heat:
        action='L1 POWER LIMITED • charging and battery heating may compete for available wall power.'
    elif projected.get('available') and heater_no_power:
        action='BATTERY HEAT POWER LIMITED • heater demand is present but power is not currently available.'
    # Data freshness takes precedence over any historical vehicle-condition
    # action: an old heater flag is not a real-time warning.
    if ready.get('telemetry_stale') and projected.get('available'):
        state='LAST KNOWN'
        headline='STALE TESLA DATA — LAST KNOWN READINESS'
        action=f"Latest Tesla telemetry is {ready.get('telemetry_age_minutes')} minutes old; charge/thermal predictions are not live."

    # 30-minute movement / trend
    with db.connect() as con:
        old=con.execute('SELECT battery_temp_c,inside_temp_c FROM telemetry WHERE car_id=? AND ts<=? ORDER BY ts DESC LIMIT 1',(latest['car_id'],now-1800)).fetchone()
    pack_move=None if not old or cur_pack is None or old['battery_temp_c'] is None else round(cur_pack-_c2f(float(old['battery_temp_c'])),1)
    mn=_c2f(_f(latest['module_temp_min_c'])); mx=_c2f(_f(latest['module_temp_max_c'])); spread=None if mn is None or mx is None else round(mx-mn,1)
    wall_kw=_f(latest['charge_input_kw']); pack_kw=_f(latest['pack_power_kw'])
    nonpack=None if wall_kw is None or pack_kw is None else max(0.0,wall_kw-max(0.0,pack_kw))
    pack_share=None if wall_kw is None or wall_kw<=.05 or pack_kw is None else _clamp(max(0,pack_kw)/wall_kw*100,0,100)
    target_cabin=_cabin_target_f(raw)
    forecast_low=min([x['temp_f'] for x in weather.get('hours',[]) if x['ts']<=now+18*3600],default=cur_out if cur_out is not None else 99)
    season='WINTER CONDITIONS' if forecast_low<32 else 'COLD-WEATHER WATCH' if forecast_low<45 else 'MILD-WEATHER THERMAL WATCH'

    confidence='MEDIUM' if (
        weather.get('status')=='ready'
        and parked_scenario
        and all(c.get('range_calibrated') and c.get('weather_used') and c.get('weather_coverage',0)>=.9 for c in (f1,f3,f6))
    ) else 'LOW' if parked_scenario else 'UNAVAILABLE'

    # v0.8.27.4 HUMAN-READINESS-V08274
    # Human-facing explanation layer. Only score_penalty values remove points;
    # the larger check grid is context so cold air, trend, data age, etc. can be
    # visible without pretending every condition changes the Winter Score.
    diagnostics=[]
    def _diag(key,label,state,severity,detail,value=None,score_penalty=0.0,score_source=None):
        diagnostics.append({
            'key':key,'label':label,'state':state,'severity':severity,'detail':detail,
            'value':value,'score_penalty':round(max(0.0,float(score_penalty or 0.0)),2),
            'score_source':score_source,
        })

    parts_by_key={x.get('key'):x for x in score_parts}
    if projected.get('available'):
        policy_penalty=float(score_breakdown.get('policy_penalty') or 0.0)
        policy_ceiling=score_breakdown.get('policy_ceiling') or {}
        if policy_penalty > 0:
            _diag('score_policy_ceiling','READINESS POLICY CEILING','PENALTY',
                  'bad' if score_unrounded < 55 else 'warn',
                  policy_ceiling.get('reason') or 'Readiness policy ceiling applied.',
                  f"{policy_ceiling.get('score', 100):.2f}/100",policy_penalty,
                  policy_ceiling.get('key') or 'policy_ceiling')
    therm_pen=float((parts_by_key.get('thermal') or {}).get('penalty') or 0.0)
    charge_pen=float((parts_by_key.get('departure_charge') or {}).get('penalty') or 0.0)
    condition_pen=float((parts_by_key.get('vehicle_state') or {}).get('penalty') or 0.0)
    # Only these three components affect the unified 100-point score.
    if therm_pen >= .05:
        severity='bad' if dep_pack is not None and dep_pack<40 else 'warn'
        _diag('score_pack_temp','DEPARTURE PACK TEMPERATURE','PENALTY',severity,
              f'Predicted departure pack {dep_pack:.1f}°F; nonlinear thermal credit; full credit starts at 50°F.',
              f'{dep_pack:.1f}°F',therm_pen,'thermal')
    if charge_pen >= .05:
        _diag('score_departure_charge','DEPARTURE SOC BELOW REFERENCE','PENALTY',
              'bad' if dep_soc is not None and dep_soc < 35 else 'warn',
              f'Predicted departure SOC {dep_soc:.1f}%; nonlinear charge reserve credit with full credit at the 80% reference.',
              f'{dep_soc:.1f}% / 80%',charge_pen,'departure_charge')
    if condition_pen >= .05:
        _diag('score_vehicle_state','CURRENT VEHICLE LIMITATION','PENALTY','warn',
              'Currently observed heater-power and module-spread limitations are provisionally carried into the departure score; they may change.',
              'CURRENT BASELINE',condition_pen,'vehicle_state')
    # Unscored advisory: route arrival reserve & forecast evidence are still
    # available, but do not alter the shared-scale gauge.
    _diag('prediction_confidence','FORECAST EVIDENCE','CHECK',
          'warn' if evidence<55 else 'info',
          'Confidence describes prediction evidence, not a separate readiness-score penalty.',
          f'{evidence:.0f}% evidence')
    coverage=(projected.get('sensor_coverage') or {})
    if coverage.get('complete') is False:
        _diag('sensor_coverage','VEHICLE SENSOR COVERAGE','PARTIAL','warn',
              'Some optional Tesla heater-power or module-temperature fields are absent. Missing readings are not proof of a healthy vehicle.',
              f"{len(coverage.get('missing') or [])} unavailable")
    if projected.get('available') and projected.get('state')=='WATCH' and score_unrounded>=75:
        _diag('cold_pack_status_guard','COLD PACK SAFETY POLICY','WATCH','warn',
              'A pack at or below freezing or active system limitation blocks READY regardless of numeric points.','STATUS OVERRIDE')
    _diag('shared_scale_basis','READINESS SCALE','MATCHED','good',
          'Right Now and Next Departure both use 55% charge, 35% pack temperature, and 10% observed vehicle conditions. Only measured versus forecast inputs differ.',
          '55 / 35 / 10')
    if not projected.get('available'):
        _diag('forecast_missing','DEPARTURE SCORE','UNAVAILABLE','warn',action,'—')

    routine=ready.get('routine') or {}
    rdyn=ready.get('dynamics') or {}
    schedule=ready.get('departure_learning') or {}
    commute_samples=int(routine.get('samples') or 0)
    cold_samples=int(rdyn.get('cold_samples') or 0)
    l1_samples=int(rdyn.get('l1_samples') or 0)
    schedule_conf=_f(schedule.get('confidence')) if schedule else None
    # Cold-soak / L1 / commute evidence remains advisory rather than part
    # of this shared-scale score; forecast confidence is displayed above.
    # Broad live readiness checks. These do not deduct points unless a matching
    # active score card above explicitly shows a point value.
    if min_pack is None:_diag('pack_forecast','PACK FORECAST','UNAVAILABLE','warn','The observed operating state has no supported forecast.','—')
    elif min_pack < 32:_diag('pack_forecast','PACK FORECAST','FREEZING','bad',f'Coldest projected pack is {min_pack:.1f}°F.',f'{min_pack:.1f}°F')
    elif min_pack < 50:_diag('pack_forecast','PACK FORECAST','COLD','warn','Coldest projected pack is below the 50°F ready threshold.',f'{min_pack:.1f}°F')
    else:_diag('pack_forecast','PACK FORECAST','READY','good','Projected pack temperature stays in the full-credit range.',f'{min_pack:.1f}°F')

    if forecast_low < 20:_diag('outside_air','OUTSIDE AIR','VERY COLD','bad','Deep-winter outside air increases cold-soak exposure.',f'{forecast_low:.1f}°F')
    elif forecast_low < 32:_diag('outside_air','OUTSIDE AIR','BELOW FREEZING','warn','Forecast air drops below freezing; pack retention matters more.',f'{forecast_low:.1f}°F')
    elif forecast_low < 45:_diag('outside_air','OUTSIDE AIR','COLD WATCH','info','Cool air is being included in the thermal plan.',f'{forecast_low:.1f}°F')
    else:_diag('outside_air','OUTSIDE AIR','MILD','good','No strong cold-air stress in the current forecast.',f'{forecast_low:.1f}°F')

    dep_pack_val=_f(ready.get('predicted_departure_pack_f'))
    if dep_pack_val is None:_diag('departure_pack','PACK AT DEPARTURE','LEARNING','info','Departure pack temperature is not stable enough to call yet.','—')
    elif dep_pack_val < 32:_diag('departure_pack','PACK AT DEPARTURE','TOO COLD','bad','Predicted pack temperature at departure is below freezing.',f'{dep_pack_val:.1f}°F')
    elif dep_pack_val < target_pack:_diag('departure_pack','PACK AT DEPARTURE','WARM-UP RANGE','warn',f'Predicted pack is below the {target_pack:.0f}°F preferred target.',f'{dep_pack_val:.1f}°F')
    else:_diag('departure_pack','PACK AT DEPARTURE','READY','good','Predicted departure pack meets the preferred warm target.',f'{dep_pack_val:.1f}°F')

    if arrival is None:_diag('arrival_reserve','ARRIVAL RESERVE','LEARNING','info','Trip-energy learning has not produced a stable arrival SOC yet.','—')
    elif arrival < 20:_diag('arrival_reserve','ARRIVAL RESERVE','LOW','bad','Projected arrival reserve is low.',f'{arrival:.0f}%')
    elif arrival < 30:_diag('arrival_reserve','ARRIVAL RESERVE','THIN','warn','Projected arrival is below the full-credit reserve.',f'{arrival:.0f}%')
    else:_diag('arrival_reserve','ARRIVAL RESERVE','HEALTHY','good','Projected arrival retains a healthy SOC reserve.',f'{arrival:.0f}%')

    # Winter route uncertainty stays advisory; identical current/departure
    # physical inputs must earn identical scores under the 55/35/10 scale.
    tpred=ready.get('trip_prediction') or {}
    buffered=_f(tpred.get('arrival_soc_buffered'))
    margin=_f(tpred.get('soc_planning_buffer_pp'))
    if arrival is not None and buffered is not None and margin is not None:
        _diag('arrival_planning_buffer','WINTER SOC PLANNING BUFFER',
              'WATCH' if buffered<20 else 'ESTIMATED',
              'warn' if buffered<20 else 'info',
              'Nominal predicted arrival minus 2x historical trip-model MAE. This is not a guarantee or calibrated confidence interval.',
              f'{buffered:.1f}% buffered / {arrival:.1f}% nominal')
    elif arrival is not None:
        _diag('arrival_planning_buffer','WINTER SOC PLANNING BUFFER','LEARNING','warn',
              'No valid trip-model error estimate is available; nominal arrival is not uncertainty-adjusted.','UNAVAILABLE')
    empirical=tpred.get('historical_comparison') or {}
    if tpred.get('empirical_floor_applied'):
        baseline=_f(empirical.get('median_soc_drop'))
        model=_f(tpred.get('model_soc_drop'))
        _diag('commute_empirical_guard','COMMUTE SOC REALITY CHECK','CORRECTED','warn',
              f"The current trip forecast was below the {baseline:.1f}% observed median from {empirical.get('count',0)} comparable completed {str(empirical.get('window','')).lower()} drives. The planning and score arrival SOC use this historical floor. This matches time/distance, not GPS route.",
              f'{model:.1f}% model / {baseline:.1f}% measured' if model is not None else f'{baseline:.1f}% observed baseline')
    elif empirical.get('status')!='SUPPORTED':
        _diag('commute_empirical_guard','COMMUTE SOC REALITY CHECK','LEARNING','info',
               'Fewer than 8 trustworthy comparable drives matched this departure; questionable energy/SOC segments are excluded. No empirical SOC floor applied.',
              f"{empirical.get('count',0)} MATCHED DRIVES")
    if tpred.get('historical_disagreement_flag'):
        diff=_f(tpred.get('historical_disagreement_pp'))
        _diag('trip_model_disagreement','TRIP CONSUMPTION DISAGREEMENT','VERIFY','warn',
              'Trip model and same-distance/time historical median differ substantially. They are not GPS-route matched; the model was not reduced.',
              f'{diff:+.1f} pp' if diff is not None else 'CHECK')
    if int(empirical.get('excluded_energy_soc_mismatch') or 0):
        _diag('event_soc_consistency','DRIVE EVENT PLAUSIBILITY','FILTERED','warn',
              'Completed-drive rows with implausible energy versus SOC values were excluded only from the empirical comparison, not deleted or retrained.',
              f"{empirical.get('excluded_energy_soc_mismatch')} excluded")
    coverage=tpred.get('weather_coverage') or {}
    cov_status=str(coverage.get('status') or 'UNKNOWN')
    if cov_status in ('OUTSIDE_OBSERVED_RANGE','INSUFFICIENT_COLD_DRIVES'):
        low=coverage.get('observed_min_f')
        high=coverage.get('observed_max_f')
        bounds=f'{low}°F to {high}°F' if low is not None and high is not None else 'unknown'
        _diag('winter_energy_coverage','COLD TRIP MODEL EVIDENCE','NOT VERIFIED','bad',
              f'Cold-trip SOC estimates may be unreliable. Observed drive ambient range: {bounds}; only {coverage.get("cold_drive_samples",0)} qualifying drives at or below 45°F. Do not rely on the nominal arrival value alone.',
              'COLLECTING COLD TRIPS')
    predicted_ambient=_f(ready.get('predicted_departure_outside_f'))
    if predicted_ambient is not None:
        basis='hourly weather forecast' if ready.get('hourly_forecast_used') else 'current ambient fallback'
        _diag('departure_weather','AIR AT NEXT DEPARTURE',
              'FORECAST' if ready.get('hourly_forecast_used') else 'FALLBACK',
              'info' if ready.get('hourly_forecast_used') else 'warn',
              f'Outside air used for the trip-energy and passive pack-cooling estimate: {basis}.',
              f'{predicted_ambient:.1f}°F')

    if dep_soc is None:_diag('departure_soc','DEPARTURE CHARGE','LEARNING','info','GHOST is still learning departure SOC.','—')
    elif dep_soc+0.5 < target:_diag('departure_soc','DEPARTURE CHARGE','BELOW TARGET','warn',f'Predicted departure charge is below the {target:.0f}% target.',f'{dep_soc:.0f}%')
    else:_diag('departure_soc','DEPARTURE CHARGE','ON TARGET','good','Predicted departure charge meets the configured target.',f'{dep_soc:.0f}%')

    next_prob=_f(ready.get('departure_probability'))
    if schedule_conf is None:_diag('schedule','DEPARTURE PATTERN','LEARNING','info','GHOST is separating routine departures from random trips.','—')
    elif schedule_conf < 60:_diag('schedule','DEPARTURE PATTERN','LEARNING','warn','Observed departure timing is still variable.',f'{schedule_conf:.0f}% learned')
    else:_diag('schedule','DEPARTURE PATTERN','LEARNED','good','Routine timing is strongly learned; random trips remain allowed.',f'{schedule_conf:.0f}% learned')
    if next_prob is not None:
        p=next_prob*100.0; st='LIKELY' if p>=65 else 'POSSIBLE' if p>=40 else 'LOW CONFIDENCE'
        _diag('next_trip','NEXT TRIP WINDOW',st,'good' if p>=65 else 'info','This is the next-window probability, not overall schedule quality.',f'{p:.0f}%')

    _diag('commute_memory','COMMUTE MEMORY','READY' if commute_samples>=15 else 'BUILDING','good' if commute_samples>=15 else 'info','First-drive history teaches normal trip SOC use and timing.',f'{commute_samples} events')
    _diag('cold_memory','COLD-SOAK MEMORY','READY' if cold_samples>=15 else 'BUILDING','good' if cold_samples>=15 else 'info','Parked cold-weather history teaches how quickly the pack follows outside air.',f'{cold_samples} events')
    _diag('charge_memory','L1 CHARGE MEMORY','READY' if l1_samples>=10 else 'BUILDING','good' if l1_samples>=10 else 'info','Charging history teaches overnight SOC gain and charge timing.',f'{l1_samples} events')

    if weather.get('status')=='ready':_diag('weather','FORECAST LINK','LIVE','good','Hourly outside-air forecast is available.',str(weather.get('source') or 'weather'))
    elif weather.get('hours'):_diag('weather','FORECAST LINK','CACHED','warn','GHOST is using a cached forecast until refresh.','CACHED')
    else:_diag('weather','FORECAST LINK','FALLBACK','warn','No hourly forecast; current outside air is the fallback.','AMBIENT')

    if parked_scenario:
        _diag('thermal_ai','PACK THERMAL OUTLOOK','CONDITIONAL','info',
              f"{trajectory.source}. Assumes the observed parking and charging state persists. "
              f"Prospective scoring has {learning['independent_sessions']} independent parking sessions.",
              trajectory.model.upper())
    else:
        _diag('thermal_ai','PACK THERMAL OUTLOOK','UNAVAILABLE','warn',
              f"Observed state: {trajectory.observed_state.replace('_', ' ')}. {trajectory.source}.",'—')

    if nk>=5:_diag('retention','THERMAL RETENTION MEMORY','READY','good','Enough parked thermal events exist for the retention model.',f'{nk} events')
    elif nk>=3:_diag('retention','THERMAL RETENTION MEMORY','BUILDING','info','More parked-temperature events will tighten the model.',f'{nk} events')
    else:_diag('retention','THERMAL RETENTION MEMORY','THIN','warn','Very little parked thermal history is available.',f'{nk} events')

    heat_rate=_f(rdyn.get('precondition_heat_f_hr'))
    if heat_rate is not None and heat_rate>0.5:_diag('warmup_memory','WARM-UP LEARNING','READY','good','Observed pack-heating rate can time preconditioning.',f'{heat_rate:.1f}°F/hr')
    elif dep_pack_val is not None and dep_pack_val < target_pack:_diag('warmup_memory','WARM-UP LEARNING','NEEDS DATA','warn','Pack may need heat, but GHOST has not learned a reliable heat rate yet.','LEARNING')
    else:_diag('warmup_memory','WARM-UP LEARNING','STANDBY','info','A learned heat rate is not currently required.','—')

    age_min=max(0.0,(now-(_f(latest['ts']) or now))/60.0)
    if age_min>30:_diag('telemetry','TESLA TELEMETRY','STALE','bad','The newest vehicle sample is too old for strong live context.',f'{age_min:.0f} min old')
    elif age_min>10:_diag('telemetry','TESLA TELEMETRY','AGING','warn','A fresh Tesla sample would improve the live picture.',f'{age_min:.0f} min old')
    else:_diag('telemetry','TESLA TELEMETRY','FRESH','good','Live vehicle context is current.',f'{age_min:.0f} min old')

    if pack_move is None:_diag('pack_trend','PACK TREND','LEARNING','info','Not enough recent history for a 30-minute pack trend.','—')
    elif pack_move <= -5:_diag('pack_trend','PACK TREND','COOLING FAST','bad','Pack temperature has dropped quickly.',f'{pack_move:+.1f}°F / 30m')
    elif pack_move <= -2:_diag('pack_trend','PACK TREND','COOLING','warn','Pack is cooling noticeably.',f'{pack_move:+.1f}°F / 30m')
    elif pack_move >= 2:_diag('pack_trend','PACK TREND','WARMING','good','Pack temperature is rising.',f'{pack_move:+.1f}°F / 30m')
    else:_diag('pack_trend','PACK TREND','STABLE','good','Pack temperature is holding steady.',f'{pack_move:+.1f}°F / 30m')

    if spread is None:_diag('module_balance','MODULE TEMPS','LEARNING','info','Module temperature spread is unavailable.','—')
    elif spread>12:_diag('module_balance','MODULE TEMPS','WIDE SPREAD','bad','Battery modules have a large temperature spread.',f'{spread:.1f}°F spread')
    elif spread>6:_diag('module_balance','MODULE TEMPS','WATCH','warn','Module temperature spread is wider than normal.',f'{spread:.1f}°F spread')
    else:_diag('module_balance','MODULE TEMPS','EVEN','good','Battery module temperatures are closely grouped.',f'{spread:.1f}°F spread')

    dep_ts=_f(ready.get('departure_ts')); charge_target_ts=_f(ready.get('charge_target_ts'))
    if charge_target_ts is not None and dep_ts is not None and charge_target_ts > dep_ts:_diag('charge_deadline','CHARGE DEADLINE','LATE','bad','At the learned rate, target SOC would be reached after departure.',time.strftime('%-I:%M %p',time.localtime(charge_target_ts)))
    elif charge_target_ts is not None and dep_ts is not None:_diag('charge_deadline','CHARGE DEADLINE','ON TIME','good','Target SOC should be reached before departure.',time.strftime('%-I:%M %p',time.localtime(charge_target_ts)))
    elif dep_soc is not None and dep_soc>=target:_diag('charge_deadline','CHARGE DEADLINE','SATISFIED','good','Projected departure SOC already meets the target.','READY')
    else:_diag('charge_deadline','CHARGE DEADLINE','MONITOR','info','No reliable charge-completion deadline is available yet.','—')

    plugged = _observed_flag(latest['plugged_in'])
    if plugged is None:
        _diag('power_state','CHARGE CONNECTION','UNKNOWN','info','Connection status is missing from this observation.','—')
    elif plugged:
        st='CHARGING' if str(latest['charging_state'] or '').lower()=='charging' else 'PLUGGED IN'
        _diag('power_state','CHARGE CONNECTION',st,'good','The car is connected for overnight energy management.',f'{wall_kw:.2f} kW' if wall_kw is not None else st)
    elif dep_soc is not None and dep_soc < target:_diag('power_state','CHARGE CONNECTION','UNPLUGGED','warn','Departure SOC is below target and the vehicle is not plugged in.','UNPLUGGED')
    else:_diag('power_state','CHARGE CONNECTION','UNPLUGGED','info','Vehicle is not plugged in; departure charge still looks acceptable.','UNPLUGGED')

    if not_enough_heat:
        _diag('rich_heat_power','L1 THERMAL SUPPORT','POWER LIMITED','bad',
              'Tesla reports that available charging power is not enough to fully support heating demand.',
              'LIMITED')
    elif heater_no_power:
        _diag('rich_heat_power','BATTERY HEATER POWER','NO POWER','bad',
              'Battery-heater demand is present but the car reports no heater power.',
              'NO POWER')
    elif plugged is None:
        _diag('rich_heat_power','THERMAL SUPPORT','UNKNOWN','info','Connection status is unavailable.','—')
    elif plugged:
        _diag('rich_heat_power','THERMAL SUPPORT','AVAILABLE','good',
              'No direct AC-power limitation for battery heating is currently reported.',
              'AVAILABLE')
    else:
        _diag('rich_heat_power','THERMAL SUPPORT','UNPLUGGED','info',
              'Thermal support will come from the battery until the car is connected to AC power.',
              'BATTERY')

    if actual_a is not None or request_a is not None or pilot_a is not None:
        bits=[]
        if actual_a is not None: bits.append(f'{actual_a:.1f}A actual')
        if request_a is not None: bits.append(f'{request_a:.1f}A requested')
        if pilot_a is not None: bits.append(f'{pilot_a:.1f}A pilot')
        sev='good'; st='NORMAL'
        if charge_util is not None and charge_util < .70:
            sev='warn'; st='LIMITED'
        elif request_gap is not None and request_gap > 2:
            sev='warn'; st='BELOW REQUEST'
        _diag('rich_charge_path','CHARGING PATH',st,sev,
              ' • '.join(bits),f'{charge_util*100:.0f}% utilization' if charge_util is not None else 'CURRENT PATH')
    else:
        _diag('rich_charge_path','CHARGING PATH','LEARNING','info',
              'Pilot/request/actual-current detail has not appeared in the latest sample yet.','—')

    active_human=[x for x in diagnostics if float(x.get('score_penalty') or 0)>=.025]
    score_breakdown['human_penalties']=active_human
    score_breakdown['human_checks']=diagnostics
    score_breakdown['human_penalty_total']=(round(sum(float(x['score_penalty']) for x in active_human),2)
                                           if projected['available'] else None)
    if projected.get('available') and abs(score_breakdown['human_penalty_total']-score_breakdown['total_penalty'])>=0.06:
        raise ValueError('Shared score penalty cards do not sum to numeric score')
    score_breakdown['human_note']='Shared 55/35/10 scale. Only scored deductions affect this readiness number; commute, weather, and evidence advisories do not alter it.'

    if not_enough_heat or heater_no_power:
        thermal_support_state='POWER LIMITED'; thermal_support_severity='bad'
    elif heater:
        thermal_support_state='HEATING'; thermal_support_severity='good'
    elif plugged is None:
        thermal_support_state='UNKNOWN'; thermal_support_severity='info'
    elif plugged:
        thermal_support_state='AVAILABLE'; thermal_support_severity='good'
    else:
        thermal_support_state='BATTERY ONLY'; thermal_support_severity='info'

    if charge_util is not None:
        charging_state_label='NORMAL' if charge_util>=.85 else ('WATCH' if charge_util>=.70 else 'LIMITED')
    elif actual_a is not None or request_a is not None or pilot_a is not None:
        charging_state_label='LIVE'
    else:
        charging_state_label='LEARNING'

    if module_spread_f is None:
        balance_state='LEARNING'; balance_severity='info'
    elif module_spread_f<=6:
        balance_state='EVEN'; balance_severity='good'
    elif module_spread_f<=12:
        balance_state='WATCH'; balance_severity='warn'
    else:
        balance_state='WIDE'; balance_severity='bad'

    readiness_context={
        'score_penalty':round(condition_pen,2),
        'charging_path':{
            'state':charging_state_label,
            'actual_a':actual_a,'requested_a':request_a,'pilot_a':pilot_a,
            'request_gap_a':request_gap,'utilization_pct':None if charge_util is None else round(charge_util*100,1),
            'wall_kw':wall_kw,'charge_limit_soc':charge_limit,'minutes_to_full_charge':minutes_full,
        },
        'thermal_support':{
            'state':thermal_support_state,'severity':thermal_support_severity,
            'not_enough_power_to_heat':not_enough_heat,'battery_heater_no_power':heater_no_power,
            'battery_heater_on':heater,'preconditioning':_observed_flag(latest['preconditioning']),
            'defrost_mode':defrost_mode,'aux_load':aux_load,
            'driver_temp_setting_f':_c2f(driver_set_c),
        },
        'pack_balance':{
            'state':balance_state,'severity':balance_severity,
            'pack_f':cur_pack,'module_min_f':module_min_f,'module_max_f':module_max_f,
            'spread_f':None if module_spread_f is None else round(module_spread_f,1),
        },
        'penalties':rich_penalties,  # details are advisory; system-condition score is already accounted for above
    }

    live_warmup=_live_warmup(latest['car_id'],latest,now)
    return {
        'source_observed_at':float(latest['ts']),'source_car_id':str(latest['car_id']),
        'generated_at':now,'headline':headline,'state':state,'score':score,'score_available':projected['available'],
        'score_breakdown':score_breakdown,'confidence_label':confidence,'action':action,
        'current':{'soc':_f(latest['battery_level']),'pack_f':cur_pack,'outside_f':cur_out,'cabin_f':cur_cabin,'cabin_target_f':target_cabin,
                   'heater_on':heater,'preconditioning':_observed_flag(latest['preconditioning']),'climate_on':_observed_flag(latest['climate_on']),
                   'charging_state':latest['charging_state'],'plugged_in':_observed_flag(latest['plugged_in']),'module_min_f':mn,'module_max_f':mx,'module_spread_f':spread,
                   'pack_move_30m_f':pack_move,'pack_voltage_v':_f(latest['pack_voltage_v']),'pack_current_a':_f(latest['pack_current_a']),
                   'wall_kw':wall_kw,'pack_kw':pack_kw,'nonpack_kw':nonpack,'pack_share_pct':pack_share},
        'forecast':[f1,f3,f6], 'coldest':cold, 'calibration':calibration, 'parked_scenario_active':parked_scenario,
        'parked_scenario_kind':scenario, 'observed_thermal_state':trajectory.observed_state,
        'thermal_recovery':f1.get('recovery'),
        'hourly_pack_forecast':all_future, 'thermal_learning':learning,
        'weather':{'status':weather.get('status'),'source':weather.get('source'),'fetched_at':weather.get('fetched_at'),'forecast_low_f':round(forecast_low,1) if forecast_low is not None else None,'outlook':[_ghost_weather_at(weather,now,h) for h in (3,6,12)]},
        'thermal':{'retention_k_per_hr':None if k is None else round(k,4),'retention_samples':nk,'target_pack_f':target_pack,'season':season,
                   'current_margin_f':None if cur_pack is None or cur_out is None else round(cur_pack-cur_out,1),'coldest_margin_f':cold.get('margin_f')},
        'departure':{'status':ready.get('status'),'confidence':ready.get('confidence'),'departure_ts':ready.get('departure_ts'),'current_soc':ready.get('current_soc'),
                     'departure_soc':ready.get('predicted_departure_soc'),'arrival_soc':ready.get('predicted_arrival_soc'),'departure_pack_f':ready.get('predicted_departure_pack_f'),'thermal_basis':ready.get('thermal_basis'),
                     'thermal_confidence_label':ready.get('thermal_confidence_label'),'departure_outside_f':ready.get('predicted_departure_outside_f'),'hourly_forecast_used':ready.get('hourly_forecast_used'),'arrival_soc_buffered':(ready.get('trip_prediction') or {}).get('arrival_soc_buffered'),
                     'thermal_model':ready.get('thermal_model'),'thermal_recovery':ready.get('thermal_recovery'),
                     'range_f':ready.get('departure_pack_range_f'),'range_evidence':ready.get('departure_pack_range_evidence'),
                     'precondition_start_ts':ready.get('suggested_precondition_start_ts'),'precondition_minutes':ready.get('suggested_precondition_minutes'),
                     'charge_target_soc':ready.get('charge_target_soc'),'charge_target_ts':ready.get('charge_target_ts'),'charging_now':ready.get('charging_now'),
                     'probability':ready.get('departure_probability'),'departure_class':ready.get('departure_class'),'departure_source':ready.get('departure_source'),
                     'departure_learning':ready.get('departure_learning',{}),
                     'routine':ready.get('routine',{}),'trip_prediction':ready.get('trip_prediction',{}),'reasons':ready.get('reasons',[])},
        'history':_thermal_history(latest['car_id'],now),'timeline':_timeline(now),'live_warmup':live_warmup,
        'readiness_context':readiness_context,
        'notes':['Shared score v1: same 55/35/10 formula as Right Now; safety-policy status overrides can block READY without changing numeric points.','Readiness score is a transparent operational condition score, not route guarantee or model accuracy.','Parked outlook assumes the observed operating conditions persist. Forecasts and departure use the same local temperature trajectory.','Hourly weather contributes to departure temperature; plausible comparable completed drives can apply a conservative trip SOC floor without altering the trained model.']
    }
