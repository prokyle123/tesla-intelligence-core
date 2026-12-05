from __future__ import annotations
import fcntl, json, math, statistics, time
from . import config, db
from .event_evidence import classify_event, measured_charge_kw, odometer_interval, preferred_observations

def _f(v):
    try:
        x=float(v); return x if math.isfinite(x) else None
    except Exception:return None

def _mean(vals):
    vals=[x for x in (_f(v) for v in vals) if x is not None]
    return sum(vals)/len(vals) if vals else None

def _median(vals):
    vals=[x for x in (_f(v) for v in vals) if x is not None]
    return statistics.median(vals) if vals else None

# GHOST-L1-FASTCHARGE-GUARD-V1: classify L1 conservatively, without changing historical records.
def _l1_soc_rate(row):
    """SOC percentage points/hour only when the stored event is plausibly Level 1.

    Cross-check the measured charge power, energy gain / elapsed time, and SOC gain rate.
    A zero or missing power field alone is NOT proof of low-power charging.
    Returns None for uncertain events; they do not teach the L1 charging-rate median.
    """
    minutes = _f(row['duration_min'])
    gained = _f(row['soc_change'])
    measured_kw = _f(row['avg_charge_power_kw'])
    added_kwh = _f(row['charge_energy_added_kwh'])
    if minutes is None or minutes < 10.0 or gained is None or gained <= 0.0:
        return None
    rate = gained * 60.0 / minutes
    # Tesla's Level 1 charging cannot replenish a large fraction of the pack per hour.
    # Leave generous headroom for SOC rounding on short (10-minute) events.
    if rate > 7.5:
        return None
    if measured_kw is not None and (measured_kw < 0.0 or measured_kw > 2.5):
        return None
    # The event energy counter independently catches 230 kW charging when
    # charge_input_kw was reported as zero. Never trust zero/missing avg power alone.
    derived_kw = None
    if added_kwh is not None:
        if added_kwh < 0.0:
            return None
        derived_kw = added_kwh * 60.0 / minutes
        if derived_kw > 2.5:
            return None
    if measured_kw is None or measured_kw == 0.0:
        # Unknown power requires some positive independent energy evidence.
        if derived_kw is None or not (0.25 <= derived_kw <= 2.5):
            return None
    return rate


def _segment_metric(seg,event_type):
    a,b=seg[0],seg[-1]
    start_ts=float(a['ts']); end_ts=float(b['ts']); dur=max(0.0,(end_ts-start_ts)/60.0)
    so=_f(a['odometer_km']); eo=_f(b['odometer_km']); dist=None if so is None or eo is None else max(0.0,eo-so)
    if event_type == 'drive':
        intervals = [odometer_interval(first, second) for first, second in zip(seg, seg[1:])]
        dist = sum(intervals) if all(distance is not None for distance in intervals) else None
    ss=_f(a['battery_level']); es=_f(b['battery_level']); soc=None if ss is None or es is None else es-ss
    sp=_f(a['battery_temp_c']); ep=_f(b['battery_temp_c']); pchg=None if sp is None or ep is None else ep-sp
    le0=_f(a['lifetime_energy_used_kwh']); le1=_f(b['lifetime_energy_used_kwh']); used=None
    if le0 is not None and le1 is not None and le1>=le0: used=le1-le0
    er0=_f(a['energy_remaining_kwh']); er1=_f(b['energy_remaining_kwh']); erd=None if er0 is None or er1 is None else er1-er0
    if used is None and event_type=='drive' and erd is not None and erd<0: used=-erd
    miles=None if dist is None else dist*0.621371
    whmi=None if not used or not miles or miles<0.1 else used*1000.0/miles
    charge_added = None
    charge_power = None
    if event_type == 'charge':
        readings = [v for r in seg if (v := measured_charge_kw(r)) is not None]
        charge_power = _mean(readings)
        counters = [v for r in seg if (v := _f(r['charge_energy_added_kwh'])) is not None]
        if (len(counters) >= 2 and seg[0]['charge_energy_added_kwh'] is not None
                and seg[-1]['charge_energy_added_kwh'] is not None
                and all(last >= first for first, last in zip(counters, counters[1:]))):
            charge_added = counters[-1] - counters[0]
    avg_out=_mean([r['outside_temp_c'] for r in seg]); avg_pack=_mean([r['battery_temp_c'] for r in seg])
    vals_out=[_f(r['outside_temp_c']) for r in seg]; vals_out=[x for x in vals_out if x is not None]
    meta={
      'regime':event_type,
      'telemetry_source':a['source'],
      'start_state':a['state'],'end_state':b['state'],
      'start_shift':a['shift_state'],'end_shift':b['shift_state'],
      'plugged_fraction':round(sum(bool(r['plugged_in']) for r in seg)/max(1,len(seg)),3),
      'heater_fraction':round(sum(bool(r['battery_heater_on']) for r in seg if r['battery_heater_on'] is not None)/max(1,sum(r['battery_heater_on'] is not None for r in seg)),3) if seg else 0,
      'climate_fraction':round(sum(bool(r['climate_on']) for r in seg if r['climate_on'] is not None)/max(1,sum(r['climate_on'] is not None for r in seg)),3) if seg else 0,
    }
    return {
      'car_id':str(a['car_id']),'event_type':event_type,'start_ts':start_ts,'end_ts':end_ts,'duration_min':dur,'source_points':len(seg),
      'start_soc':ss,'end_soc':es,'soc_change':soc,'start_pack_c':sp,'end_pack_c':ep,'pack_change_c':pchg,'avg_pack_c':avg_pack,
      'avg_outside_c':avg_out,'min_outside_c':min(vals_out) if vals_out else None,'max_outside_c':max(vals_out) if vals_out else None,
      'start_odometer_km':so,'end_odometer_km':eo,'distance_km':dist,'energy_used_kwh':used,'energy_remaining_delta_kwh':erd,
      'avg_pack_power_kw':_mean([r['pack_power_kw'] for r in seg]),
      'avg_charge_power_kw':charge_power,
      'charge_energy_added_kwh':charge_added,'wh_per_mile':whmi,'metadata_json':json.dumps(meta,separators=(',',':'))
    }

def _keep(e):
    t=e['event_type']; d=e['duration_min'] or 0; dist=e['distance_km'] or 0
    if t=='drive': return dist>=0.2 or (dist>0 and d>=2)
    if t in {'charge','precondition'}: return d>=3
    if t in {'cold_soak','sleep','park'}: return d>=30
    return d>=5

EVENT_COLUMNS = (
    'ts', 'car_id', 'source', 'state', 'shift_state', 'speed_kmh', 'odometer_km',
    'charging_state', 'plugged_in', 'charge_input_kw', 'charger_power_kw',
    'preconditioning', 'climate_on', 'battery_heater_on', 'battery_level',
    'outside_temp_c', 'battery_temp_c', 'lifetime_energy_used_kwh',
    'energy_remaining_kwh', 'charge_energy_added_kwh', 'pack_power_kw',
)


def _odometer_discontinuity(previous, row, event_type):
    start = _f(previous['odometer_km'])
    end = _f(row['odometer_km'])
    if start is None or end is None or abs(end - start) <= 0.1:
        return False
    return event_type != 'drive' or odometer_interval(previous, row) is None


def extract_events(rows, *, preselected=False):
    observations = list(rows if preselected else preferred_observations(rows))
    max_gap = config.EVENT_MAX_GAP_MINUTES * 60
    current = []
    current_label = None
    for index, row in enumerate(observations):
        previous = observations[index - 1] if index else None
        following = observations[index + 1] if index + 1 < len(observations) else None
        label = classify_event(row, previous, following)
        if current and (label != current_label or row['source'] != current[-1]['source']
                        or not 0 < row['ts'] - current[-1]['ts'] <= max_gap
                        or _odometer_discontinuity(current[-1], row, label)):
            if len(current) >= 2:
                event = _segment_metric(current, current_label)
                if _keep(event):
                    yield event
            current = []
        if label is not None:
            current_label = label
            current.append(row)
    if len(current) >= 2:
        event = _segment_metric(current, current_label)
        if _keep(event):
            yield event


def rebuild_events(days:int|None=None):
    db.init_db()
    # Serialize event builders without blocking telemetry writes during extraction.
    lock_path = config.DB_PATH.with_suffix(config.DB_PATH.suffix + '.events.lock')
    with lock_path.open('a') as lock:
        fcntl.flock(lock, fcntl.LOCK_EX)
        return _rebuild_events(days)


def _rebuild_events(days):
    days = int(days or config.EVENT_LOOKBACK_DAYS)
    car = db.latest_car_id()
    if not car:
        return {'status': 'waiting', 'events': 0, 'reason': 'no telemetry'}
    now = time.time()
    boundary_key = 'event_evidence_forward_v1:' + car
    with db.connect() as con:
        forward_after = db.get_state(boundary_key)
        if forward_after is None:
            latest_event = con.execute(
                'SELECT MAX(end_ts) FROM vehicle_events WHERE car_id=?', (car,)
            ).fetchone()[0]
            last_sample = con.execute('SELECT MAX(ts) FROM telemetry WHERE car_id=?', (car,)).fetchone()[0]
            if last_sample is None:
                return {'status': 'waiting', 'events': 0, 'reason': 'no telemetry at boundary'}
            forward_after = max(value for value in (latest_event, last_sample) if value is not None)
            if forward_after > now + 300:
                return {'status': 'waiting', 'events': 0, 'reason': 'invalid event boundary'}
            db.set_state(boundary_key, forward_after)
        cutoff = max(forward_after, now - days * 86400)
        at_boundary = con.execute(
            'SELECT MIN(start_ts) FROM vehicle_events WHERE car_id=? AND start_ts>? AND start_ts<? AND end_ts>=?',
            (car, forward_after, cutoff, cutoff),
        ).fetchone()[0]
        if at_boundary is not None:
            cutoff = at_boundary
        rows = con.execute(
            f"SELECT {','.join(EVENT_COLUMNS)} FROM telemetry WHERE car_id=? AND ts>=? AND ts>? ORDER BY ts,id",
            (car, cutoff, forward_after),
        ).fetchall()
    if len(rows) < 2:
        return {'status': 'waiting', 'events': 0, 'reason': 'not enough telemetry'}
    events = list(extract_events(rows))
    with db.connect() as con:
        fields=['car_id','event_type','start_ts','end_ts','duration_min','source_points','start_soc','end_soc','soc_change','start_pack_c','end_pack_c','pack_change_c','avg_pack_c','avg_outside_c','min_outside_c','max_outside_c','start_odometer_km','end_odometer_km','distance_km','energy_used_kwh','energy_remaining_delta_kwh','avg_pack_power_kw','avg_charge_power_kw','charge_energy_added_kwh','wh_per_mile','metadata_json']
        con.execute('DELETE FROM vehicle_events WHERE car_id=? AND start_ts>=? AND start_ts>?',
                    (car, cutoff, forward_after))
        for e in events:
            con.execute(f"INSERT OR REPLACE INTO vehicle_events({','.join(fields)}) VALUES({','.join('?' for _ in fields)})",[e.get(f) for f in fields])
    summary=event_summary(days)
    out={'status':'complete','events':len(events),'telemetry_rows':len(rows),'days':days,'finished_at':time.time(),'summary':summary}
    db.set_state('event_engine',out)
    return out

def event_summary(days:int=60):
    cutoff=time.time()-int(days)*86400
    with db.connect() as con:
        rows=con.execute('SELECT * FROM vehicle_events WHERE start_ts>=? ORDER BY start_ts DESC',(cutoff,)).fetchall()
    counts={};
    for r in rows:counts[r['event_type']]=counts.get(r['event_type'],0)+1
    drives=[r for r in rows if r['event_type']=='drive']; charges=[r for r in rows if r['event_type']=='charge']; cold=[r for r in rows if r['event_type']=='cold_soak']; pre=[r for r in rows if r['event_type']=='precondition']
    return {
      'counts':counts,'total':len(rows),
      'drive_distance_mi':round(sum((r['distance_km'] or 0)*0.621371 for r in drives),1),
      'median_drive_wh_mi':None if not drives else _median([r['wh_per_mile'] for r in drives]),
      'median_drive_soc_drop':None if not drives else _median([-(r['soc_change']) for r in drives if r['soc_change'] is not None and r['soc_change']<0]),
      'median_l1_soc_per_hr':_median([rate for r in charges if (rate := _l1_soc_rate(r)) is not None]),
      'median_precondition_heat_f_hr':_median([(r['pack_change_c']*1.8)/(r['duration_min']/60) for r in pre if r['duration_min'] and r['duration_min']>=5 and r['pack_change_c'] is not None and r['pack_change_c']>0]),
      'cold_soak_events':len(cold),'precondition_events':len(pre),'charge_events':len(charges),'drive_events':len(drives),
    }

def routine_profile(days:int=45):
    cutoff=time.time()-days*86400
    with db.connect() as con:
        drives=con.execute("SELECT * FROM vehicle_events WHERE event_type='drive' AND start_ts>=? AND distance_km>=5 ORDER BY start_ts",(cutoff,)).fetchall()

    configured_minute=None
    if config.EXPECTED_DEPARTURE and ':' in config.EXPECTED_DEPARTURE:
        try:
            h,m=(int(x) for x in config.EXPECTED_DEPARTURE.split(':',1))
            if 0<=h<24 and 0<=m<60: configured_minute=h*60+m
        except Exception:
            configured_minute=None

    learned_minute=None
    learned_confidence=0
    learned_status={}
    if config.DEPARTURE_LEARNING_ENABLED:
        try:
            from .departure_learning import schedule_status
            learned_status=schedule_status(refresh=True)
            if learned_status.get('routine_minute') is not None:
                learned_minute=int(learned_status['routine_minute'])
            learned_confidence=int(learned_status.get('confidence') or 0)
        except Exception:
            learned_status={}

    # The learned first-drive morning cluster replaces the old hard-coded override
    # as evidence accumulates. The 06:00 value remains only as the cold-start seed.
    if learned_minute is not None and int(learned_status.get('routine_samples') or 0) >= 3:
        commute_minute=learned_minute
        selection_mode='learned-window'
    elif configured_minute is not None:
        commute_minute=configured_minute
        selection_mode='anchor-window'
    else:
        commute_minute=None
        selection_mode='first-drive'

    byday={}
    if commute_minute is not None:
        window=int(config.EXPECTED_DEPARTURE_WINDOW_MINUTES)
        for r in drives:
            lt=time.localtime(float(r['start_ts']))
            if lt.tm_wday>=5:
                continue
            minute=lt.tm_hour*60+lt.tm_min
            delta=abs(minute-commute_minute)
            delta=min(delta,1440-delta)
            key=time.strftime('%Y-%m-%d',lt)
            if delta<=window:
                prev=byday.get(key)
                if prev is None or delta<prev[0]:
                    byday[key]=(delta,r)
        sample=[v[1] for _,v in sorted(byday.items())]
    else:
        for r in drives:
            key=time.strftime('%Y-%m-%d',time.localtime(float(r['start_ts'])))
            byday.setdefault(key,r)
        first=list(byday.values())
        work=[r for r in first if time.localtime(float(r['start_ts'])).tm_wday<5]
        sample=work if len(work)>=5 else first

    if not sample:
        return {'status':'learning','samples':0,'selection_mode':selection_mode,
                'configured_departure_text':config.EXPECTED_DEPARTURE or None,
                'schedule_confidence':learned_confidence,
                'learned_departure_text':learned_status.get('routine_text')}
    mins=[time.localtime(float(r['start_ts'])).tm_hour*60+time.localtime(float(r['start_ts'])).tm_min for r in sample]
    dep=int(round(statistics.median(mins))); mad=statistics.median([min(abs(x-dep),1440-abs(x-dep)) for x in mins]) if mins else None
    dists=[r['distance_km']*0.621371 for r in sample if r['distance_km'] is not None]
    drops=[-r['soc_change'] for r in sample if r['soc_change'] is not None and r['soc_change']<0]
    whmi=[r['wh_per_mile'] for r in sample if r['wh_per_mile'] is not None and 50<r['wh_per_mile']<1000]
    return {'status':'learned','samples':len(sample),'selection_mode':selection_mode,
            'configured_departure_text':config.EXPECTED_DEPARTURE or None,
            'learned_departure_text':learned_status.get('routine_text'),
            'schedule_confidence':learned_confidence,
            'departure_minute':dep,'departure_text':f'{dep//60:02d}:{dep%60:02d}',
            'departure_mad_min':round(float(mad or 0),1),'distance_mi':None if not dists else round(statistics.median(dists),1),
            'soc_drop':None if not drops else round(statistics.median(drops),2),'wh_per_mile':None if not whmi else round(statistics.median(whmi),1)}

def learned_dynamics(days:int=60):
    cutoff=time.time()-days*86400
    with db.connect() as con:
        rows=con.execute('SELECT * FROM vehicle_events WHERE start_ts>=? ORDER BY start_ts',(cutoff,)).fetchall()
    cold=[r for r in rows if r['event_type']=='cold_soak']; pre=[r for r in rows if r['event_type']=='precondition']; charges=[r for r in rows if r['event_type']=='charge']; park=[r for r in rows if r['event_type'] in {'park','sleep','cold_soak'}]
    ks=[]; cool=[]
    for r in cold:
        h=(r['duration_min'] or 0)/60
        s=_f(r['start_pack_c']); e=_f(r['end_pack_c']); a=_f(r['avg_outside_c'])
        if h>0.5 and s is not None and e is not None and a is not None and s-a>1 and e-a>0.3:
            ratio=(e-a)/(s-a)
            if 0<ratio<1.2:
                k=-math.log(ratio)/h
                if 0<k<2:ks.append(k)
        if h>0.5 and r['pack_change_c'] is not None:cool.append(r['pack_change_c']*1.8/h)
    charge_rates=[rate for r in charges if (rate := _l1_soc_rate(r)) is not None]
    # v1.4: only learn a battery warm-up rate from *verified heater-on*
    # sessions. 'preconditioning' alone often means cabin climate, and
    # cherry-picking only positive pack deltas inflates the estimated rate.
    # Include cooling observations in the median and demand independent days.
    verified_heater_rates=[]
    for r in pre:
        duration=_f(r['duration_min'])
        delta_c=_f(r['pack_change_c'])
        if duration is None or duration<10 or delta_c is None:
            continue
        try:
            meta=json.loads(r['metadata_json'] or '{}')
        except (ValueError, TypeError):
            meta={}
        heater_fraction=_f(meta.get('heater_fraction')) if isinstance(meta,dict) else None
        if heater_fraction is None or heater_fraction<0.5:
            continue
        rate=delta_c*1.8/(duration/60)
        if not math.isfinite(rate) or abs(rate)>60:
            continue
        verified_heater_rates.append((float(r['start_ts']), rate))
    heater_days={time.strftime('%Y-%m-%d',time.localtime(ts)) for ts,_ in verified_heater_rates}
    confirmed_heat_rate=_median([rate for _,rate in verified_heater_rates])
    if (len(verified_heater_rates)<3 or len(heater_days)<2 or
            confirmed_heat_rate is None or not (0.5<=confirmed_heat_rate<=35)):
        confirmed_heat_rate=None
    standby=[-r['soc_change']/((r['duration_min'] or 1)/60) for r in park if r['soc_change'] is not None and r['soc_change']<0 and (r['duration_min'] or 0)>=60]
    pre_soc=[-r['soc_change']/((r['duration_min'] or 1)/60) for r in pre if r['soc_change'] is not None and r['soc_change']<0 and (r['duration_min'] or 0)>=5]
    return {'cold_soak_k_per_hr':_median(ks),'cold_pack_delta_f_hr':_median(cool),'cold_samples':len(ks),
            'l1_soc_pct_hr':_median(charge_rates),'l1_samples':len(charge_rates),
            'precondition_heat_f_hr':confirmed_heat_rate,'precondition_samples':len(verified_heater_rates),
            'precondition_soc_pct_hr':_median(pre_soc),'standby_soc_pct_hr':_median(standby),'standby_samples':len(standby)}

def recent_events(limit:int=80):
    with db.connect() as con:
        rows=con.execute('SELECT * FROM vehicle_events ORDER BY start_ts DESC LIMIT ?',(max(1,min(int(limit),250)),)).fetchall()
    out=[]
    for r in rows:
        d=dict(r); d['vin_tail']=str(d.pop('car_id',''))[-6:]
        if d.get('metadata_json'):
            try:d['metadata']=json.loads(d.pop('metadata_json'))
            except Exception:d.pop('metadata_json',None)
        out.append(d)
    return out
