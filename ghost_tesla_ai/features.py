from __future__ import annotations
import bisect, math, time
from . import db, config

LEGACY_FEATURES = [
 'battery_level','usable_battery_level','outside_temp_c','inside_temp_c','battery_temp_c',
 'power_kw','speed_kmh','plugged_in','charger_power_kw','charger_voltage','charger_actual_current',
 'climate_on','preconditioning','hour_sin','hour_cos','dow_sin','dow_cos',
 'state_asleep','state_online','state_charging','state_driving'
]

V3_FEATURES = [
 'battery_level','usable_battery_level','outside_temp_c','inside_temp_c','battery_temp_c',
 'pack_power_kw','pack_voltage_v','pack_current_a','pack_current_abs_a','speed_kmh',
 'plugged_in','charger_power_kw','charge_input_kw','charger_voltage','charger_actual_current',
 'charger_pilot_current','charge_current_request','charge_request_gap_a','charge_utilization',
 'charge_limit_soc','minutes_to_full_charge','not_enough_power_to_heat',
 'climate_on','preconditioning','battery_heater_on','battery_heater_no_power',
 'defrost_mode','driver_temp_setting_c','thermal_aux_load',
 'energy_remaining_kwh','module_temp_min_c','module_temp_max_c','module_temp_spread_c',
 'pack_ambient_delta_c','module_min_ambient_delta_c','module_max_ambient_delta_c',
 'user_present','sentry_mode',
 'soc_delta_15m','pack_temp_delta_15m','cabin_temp_delta_15m','outside_temp_delta_15m',
 'avg_pack_power_15m','avg_charge_power_15m','active_fraction_15m',
 'hour_sin','hour_cos','dow_sin','dow_cos',
 'state_asleep','state_online','state_charging','state_driving'
]
BASE_FEATURES = V3_FEATURES
FEATURE_VERSION = 'v3-context-2-richtelemetry'

# Neural-only additive context.
#
# IMPORTANT:
# These are intentionally NOT part of V3_FEATURES.
# Existing tree champions therefore keep their exact feature contract.
#
# Older neural artifacts are also safe because every .pt artifact stores
# its own input_features list and live inference uses that artifact-specific
# list rather than blindly using the newest list.
NEURAL_CONTEXT_FEATURES = [
 'charge_energy_added_kwh',
 'charge_current_request_max',
 'auto_conditioning_on',

 'charge_state_charging',
 'charge_state_stopped',
 'charge_state_disconnected',
 'charge_state_complete',

 'shift_drive',
 'shift_reverse',
 'shift_park',

 'regime_driving',
 'regime_charging',
 'regime_preconditioning',
 'regime_cold_soak',
 'regime_parked',

 'soc_delta_60m',
 'pack_temp_delta_60m',
 'cabin_temp_delta_60m',
 'outside_temp_delta_60m',

 'minutes_since_drive_activity',
 'minutes_since_charge_activity',
 'minutes_since_precondition_activity',

 'charge_session_elapsed_min',
 'precondition_elapsed_min',
]

MODEL_SPECS = {
 'soc_60m': {'target':'battery_level','horizon':60,'unit':'%','label':'SOC +60 min','regime':None},
 'soc_180m': {'target':'battery_level','horizon':180,'unit':'%','label':'SOC +3 hr','regime':None},
 'cabin_temp_60m': {'target':'inside_temp_c','horizon':60,'unit':'C','label':'Cabin temp +60 min','regime':None},
 'pack_temp_60m': {'target':'battery_temp_c','horizon':60,'unit':'C','label':'Pack temp +60 min','regime':None},
 'pack_temp_180m': {'target':'battery_temp_c','horizon':180,'unit':'C','label':'Pack temp +3 hr','regime':None},
 'cold_pack_60m': {'target':'battery_temp_c','horizon':60,'unit':'C','label':'Cold-soak pack +60 min','regime':'cold_soak','min_rows':60},
 'charge_soc_60m': {'target':'battery_level','horizon':60,'unit':'%','label':'L1 charge SOC +60 min','regime':'l1_charging','min_rows':60},
 'precondition_pack_30m': {'target':'battery_temp_c','horizon':30,'unit':'C','label':'Precondition pack +30 min','regime':'preconditioning','min_rows':40},
 'park_soc_180m': {'target':'battery_level','horizon':180,'unit':'%','label':'Parked SOC +3 hr','regime':'parked','min_rows':80},
}

def _get(row,key,default=None):
    try: return row[key]
    except Exception:
        try: return row.get(key,default)
        except Exception: return default

def _n(row,key):
    v=_get(row,key)
    try:
        x=float(v); return x if math.isfinite(x) else float('nan')
    except Exception: return float('nan')

def _finite(v):
    try:
        x=float(v); return x if math.isfinite(x) else None
    except Exception: return None

def _truth(v):
    try: return bool(int(v))
    except Exception: return bool(v)

def _state_bits(state: str | None):
    s=(state or '').lower()
    return {
        'state_asleep':float(s=='asleep'),
        'state_online':float(s in {'online','awake'}),
        'state_charging':float(s=='charging'),
        'state_driving':float(s=='driving'),
    }

def classify_regime(row, prev=None, nxt=None) -> str:
    """Transparent operating-regime classifier used by both models and event extraction."""
    state=str(_get(row,'state','') or '').lower()
    shift=str(_get(row,'shift_state','') or '').upper()
    speed=_finite(_get(row,'speed_kmh')) or 0.0
    charge_state=str(_get(row,'charging_state','') or '').lower()
# GHOST-DC-L1-CLASSIFIER-GUARD-20261014
    # Tesla DC fast charging can report charge_input_kw=0 while charger_power_kw is positive.
    # Use both live power signals, not a fallback that only runs for None.
    charge_input_kw=_finite(_get(row,'charge_input_kw'))
    charger_power_kw=_finite(_get(row,'charger_power_kw'))
    charge_kw=max([0.0]+[v for v in (charge_input_kw, charger_power_kw) if v is not None])
    driving = state=='driving' or shift in {'D','R','N'} or speed>2.0
    if not driving and prev is not None and nxt is not None:
        a=_finite(_get(prev,'odometer_km')); b=_finite(_get(nxt,'odometer_km'))
        if a is not None and b is not None and b-a>0.15: driving=True
    charging = charge_state=='charging' or charge_kw>0.15
    preconditioning = _truth(_get(row,'preconditioning')) or (_truth(_get(row,'climate_on')) and _truth(_get(row,'battery_heater_on')))
    if driving: return 'driving'
    if charging:
        volts=_finite(_get(row,'charger_voltage'))
        # Require positive low power AND valid household AC voltage for L1.
        # Missing/zero voltage or power is unknown, NOT evidence of Level 1.
        # DC/ambiguous charging stays generic ('charging').
        return 'l1_charging' if (0.15 < charge_kw <= 2.5 and volts is not None and 90 <= volts < 180) else 'charging'
    if preconditioning: return 'preconditioning'
    outside=_finite(_get(row,'outside_temp_c'))
    if outside is not None and outside<=config.COLD_SOAK_THRESHOLD_C: return 'cold_soak'
    if state=='asleep': return 'sleeping'
    return 'parked'

def _nearest_prior(history, target_ts):
    if not history: return None
    times=[float(_get(r,'ts') or 0) for r in history]
    j=bisect.bisect_right(times,float(target_ts))-1
    return history[j] if j>=0 else None

def _avg(history,key):
    vals=[]
    for r in history:
        v=_finite(_get(r,key))
        if v is not None: vals.append(v)
    return sum(vals)/len(vals) if vals else None

def feature_map(row, history=None) -> dict[str,float]:
    history=list(history or [row])
    ts=float(_get(row,'ts') or time.time())
    cutoff=ts-15*60
    recent=[r for r in history if float(_get(r,'ts') or 0)>=cutoff and float(_get(r,'ts') or 0)<=ts]
    prior=_nearest_prior(history,cutoff)
    if prior is None: prior=history[0] if history else row
    lt=time.localtime(ts); hour=lt.tm_hour+lt.tm_min/60
    hour_a=2*math.pi*hour/24; dow_a=2*math.pi*lt.tm_wday/7
    out={}
    direct=['battery_level','usable_battery_level','outside_temp_c','inside_temp_c','battery_temp_c','power_kw','speed_kmh','plugged_in',
            'charger_power_kw','charger_voltage','charger_actual_current','charger_pilot_current','charge_current_request',
            'charge_limit_soc','minutes_to_full_charge','not_enough_power_to_heat',
            'climate_on','preconditioning','battery_heater_on','battery_heater_no_power','defrost_mode','driver_temp_setting_c',
            'energy_remaining_kwh','pack_voltage_v','pack_current_a','pack_current_abs_a',
            'module_temp_min_c','module_temp_max_c','pack_power_kw','charge_input_kw','module_temp_spread_c','pack_ambient_delta_c',
            'module_min_ambient_delta_c','module_max_ambient_delta_c','charge_request_gap_a','charge_utilization','thermal_aux_load',
            'charge_energy_added_kwh','charge_current_request_max','auto_conditioning_on',
            'user_present','sentry_mode']
    for k in direct: out[k]=_n(row,k)
    # derive locally if a stored historical row predates the v0.3 columns
    if math.isnan(out['pack_power_kw']):
        pv=_finite(_get(row,'pack_voltage_v')); pa=_finite(_get(row,'pack_current_a'))
        out['pack_power_kw']=float('nan') if pv is None or pa is None else pv*pa/1000.0
    if math.isnan(out['charge_input_kw']):
        cv=_finite(_get(row,'charger_voltage')); ca=_finite(_get(row,'charger_actual_current')); cp=_finite(_get(row,'charger_power_kw'))
        out['charge_input_kw']=cv*ca/1000.0 if cv is not None and ca is not None else (cp if cp is not None else float('nan'))
    if math.isnan(out['module_temp_spread_c']):
        lo=_finite(_get(row,'module_temp_min_c')); hi=_finite(_get(row,'module_temp_max_c'))
        out['module_temp_spread_c']=float('nan') if lo is None or hi is None else max(0.0,hi-lo)
    if math.isnan(out['pack_ambient_delta_c']):
        p=_finite(_get(row,'battery_temp_c')); a=_finite(_get(row,'outside_temp_c'))
        out['pack_ambient_delta_c']=float('nan') if p is None or a is None else p-a
    def delta(k):
        a=_finite(_get(row,k)); b=_finite(_get(prior,k)) if prior is not None else None
        return float('nan') if a is None or b is None else a-b
    out['soc_delta_15m']=delta('battery_level')
    out['pack_temp_delta_15m']=delta('battery_temp_c')
    out['cabin_temp_delta_15m']=delta('inside_temp_c')
    out['outside_temp_delta_15m']=delta('outside_temp_c')
    pp=[]; cp=[]; active=0
    for r in recent:
        pv=_finite(_get(r,'pack_power_kw'))
        if pv is None:
            vv=_finite(_get(r,'pack_voltage_v')); aa=_finite(_get(r,'pack_current_a')); pv=None if vv is None or aa is None else vv*aa/1000.0
        if pv is not None: pp.append(pv)
        q=_finite(_get(r,'charge_input_kw'))
        if q is None:
            vv=_finite(_get(r,'charger_voltage')); aa=_finite(_get(r,'charger_actual_current')); q=None if vv is None or aa is None else vv*aa/1000.0
        if q is not None: cp.append(q)
        if classify_regime(r) in {'driving','charging','l1_charging','preconditioning'}: active+=1
    out['avg_pack_power_15m']=sum(pp)/len(pp) if pp else float('nan')
    out['avg_charge_power_15m']=sum(cp)/len(cp) if cp else float('nan')
    out['active_fraction_15m']=active/max(1,len(recent))

    # --------------------------------------------------------
    # Neural state / transition context
    # --------------------------------------------------------
    #
    # These are ADDITIVE. Existing feature meanings are not changed.
    # That is what preserves compatibility with previous artifacts.

    charge_state=str(_get(row,'charging_state','') or '').strip().lower()

    out['charge_state_charging']=float(
        charge_state=='charging'
    )

    out['charge_state_stopped']=float(
        charge_state=='stopped'
    )

    out['charge_state_disconnected']=float(
        charge_state in {
            'disconnected',
            'nopower',
            'no power'
        }
    )

    out['charge_state_complete']=float(
        charge_state in {
            'complete',
            'completed'
        }
    )

    shift=str(_get(row,'shift_state','') or '').strip().upper()

    out['shift_drive']=float(shift=='D')
    out['shift_reverse']=float(shift=='R')
    out['shift_park']=float(shift=='P')

    current_regime=classify_regime(row)

    out['regime_driving']=float(
        current_regime=='driving'
    )

    out['regime_charging']=float(
        current_regime in {
            'charging',
            'l1_charging'
        }
    )

    out['regime_preconditioning']=float(
        current_regime=='preconditioning'
    )

    out['regime_cold_soak']=float(
        current_regime=='cold_soak'
    )

    out['regime_parked']=float(
        current_regime in {
            'parked',
            'sleeping',
            'cold_soak'
        }
    )

    # --------------------------------------------------------
    # One-hour direction / trend
    # --------------------------------------------------------
    #
    # feature_map() receives the same historical window during training
    # and live prediction, so these cannot silently diverge between the two.

    cutoff60=ts-60*60

    prior60=_nearest_prior(
        history,
        cutoff60
    )

    if prior60 is None:
        prior60=history[0] if history else row

    def delta60(k):
        a=_finite(_get(row,k))
        b=_finite(_get(prior60,k)) if prior60 is not None else None

        return (
            float('nan')
            if a is None or b is None
            else a-b
        )

    out['soc_delta_60m']=delta60(
        'battery_level'
    )

    out['pack_temp_delta_60m']=delta60(
        'battery_temp_c'
    )

    out['cabin_temp_delta_60m']=delta60(
        'inside_temp_c'
    )

    out['outside_temp_delta_60m']=delta60(
        'outside_temp_c'
    )

    # --------------------------------------------------------
    # Transition clocks
    # --------------------------------------------------------
    #
    # They are capped at 60 minutes because this feature builder currently
    # receives one hour of historical context.
    #
    # 60 means "not observed during the available hour", rather than NaN.

    hist=[
        r
        for r in history
        if float(_get(r,'ts') or 0)<=ts
    ]

    def row_regime(r):
        try:
            return classify_regime(r)
        except Exception:
            return 'parked'

    def minutes_since(match):

        for rr in reversed(hist):

            if match(row_regime(rr)):

                rt=_finite(
                    _get(rr,'ts')
                )

                if rt is None:
                    return 60.0

                return min(
                    60.0,
                    max(
                        0.0,
                        (ts-rt)/60.0
                    )
                )

        return 60.0

    out['minutes_since_drive_activity']=minutes_since(
        lambda r:r=='driving'
    )

    out['minutes_since_charge_activity']=minutes_since(
        lambda r:r in {
            'charging',
            'l1_charging'
        }
    )

    out['minutes_since_precondition_activity']=minutes_since(
        lambda r:r=='preconditioning'
    )

    def session_elapsed(match,current):

        if not current:
            return 0.0

        start=ts

        for rr in reversed(hist):

            rr_ts=_finite(
                _get(rr,'ts')
            )

            if rr_ts is None:
                continue

            if not match(row_regime(rr)):
                break

            start=rr_ts

        return min(
            60.0,
            max(
                0.0,
                (ts-start)/60.0
            )
        )

    out['charge_session_elapsed_min']=session_elapsed(
        lambda r:r in {
            'charging',
            'l1_charging'
        },
        current_regime in {
            'charging',
            'l1_charging'
        }
    )

    out['precondition_elapsed_min']=session_elapsed(
        lambda r:r=='preconditioning',
        current_regime=='preconditioning'
    )

    out.update({'hour_sin':math.sin(hour_a),'hour_cos':math.cos(hour_a),'dow_sin':math.sin(dow_a),'dow_cos':math.cos(dow_a)})
    out.update(_state_bits(str(_get(row,'state','') or '')))
    return out

def row_to_features(row, feature_names=None, history=None) -> list[float]:
    names=list(feature_names or LEGACY_FEATURES)
    fm=feature_map(row,history)
    return [float(fm.get(k,float('nan'))) for k in names]

def live_feature_map(row):
    ts = float(_get(row, 'ts') or time.time())
    car = str(_get(row, 'car_id') or '')
    columns = ','.join(field for field in db.TELEMETRY_FIELDS if field != 'raw_json')
    with db.connect() as con:
        history = con.execute(
            f'SELECT {columns} FROM telemetry WHERE car_id=? AND ts BETWEEN ? AND ? ORDER BY ts,id',
            (car, ts-3600, ts),
        ).fetchall()
    return feature_map(row, history)


def live_vector(row, feature_names=None):
    features = live_feature_map(row)
    return [float(features.get(name, math.nan)) for name in (feature_names or LEGACY_FEATURES)]

def _regime_match(spec_regime,row,prev,nxt):
    if not spec_regime: return True
    r=classify_regime(row,prev,nxt)
    if spec_regime=='parked': return r in {'parked','sleeping','cold_soak'}
    return r==spec_regime

# v1.3 regime-truth: only teach specialist models from uninterrupted,
# sufficiently observed windows. General-purpose heads remain unchanged.
_SPECIALIST_MAX_GAP_S = 600.0
_SPECIALIST_TARGET_LATE_S = 180.0


def _parked_unplugged_unheated(row) -> bool:
    state = str(_get(row, 'state', '') or '').lower()
    shift = str(_get(row, 'shift_state', '') or '').upper()
    speed = _finite(_get(row, 'speed_kmh'))
    # Unknown gear while online isn't proof the vehicle stayed in Park.
    if shift != 'P' and not (state in {'asleep', 'sleeping'} and shift == ''):
        return False
    if state == 'driving' or (speed is not None and speed > 2.0):
        return False
    if _truth(_get(row, 'plugged_in')) or _truth(_get(row, 'preconditioning')):
        return False
    if _truth(_get(row, 'battery_heater_on')) or _truth(_get(row, 'climate_on')):
        return False
    if str(_get(row, 'charging_state', '') or '').lower() == 'charging':
        return False
    for field in ('charger_power_kw', 'charge_input_kw'):
        power = _finite(_get(row, field))
        if power is not None and power > 0.15:
            return False
    return True


def _actively_preconditioning(row) -> bool:
    """An observed battery-heating *specialist* session, not cabin-only climate.

    Tessie's preconditioning flag can represent cabin warming. Do not label
    it as direct battery heat unless the battery-heater sensor agrees. This
    changes only the 30-minute specialist; general regime labels are intact.
    """
    state = str(_get(row, 'state', '') or '').lower()
    shift = str(_get(row, 'shift_state', '') or '').upper()
    speed = _finite(_get(row, 'speed_kmh'))
    if state == 'driving' or shift in {'D', 'R', 'N'} or (speed is not None and speed > 2):
        return False
    return bool(_truth(_get(row, 'battery_heater_on')) and
                (_truth(_get(row, 'preconditioning')) or _truth(_get(row, 'climate_on'))))


def _specialist_window_ok(model_name: str, rows, times, i: int, j: int) -> bool:
    """True only if *each* observed sample supports the claimed future regime.

    Reject gaps rather than imagining what the car did while telemetry was absent.
    Precondition model predicts *continuous* preconditioning for 30 minutes;
    if all real sessions end sooner, training waits instead of inventing labels.
    """
    if model_name not in {'park_soc_180m', 'precondition_pack_30m'}:
        return True
    check = (_parked_unplugged_unheated if model_name == 'park_soc_180m'
             else _actively_preconditioning)
    previous = times[i]
    for k in range(i, j + 1):
        if (times[k] - previous > _SPECIALIST_MAX_GAP_S
                or _get(rows[k], 'source') != _get(rows[i], 'source')):
            return False
        if not check(rows[k]):
            return False
        previous = times[k]
    return True


def _conditional_window_barriers(regime, rows, times):
    """Cumulative count of unsupported samples or discontinuities."""
    if regime not in {'cold_soak', 'l1_charging'}:
        return None
    unsupported = [0]
    breaks = [0]
    for i, row in enumerate(rows):
        if regime == 'cold_soak':
            eligible = _parked_unplugged_unheated(row) and all(
                _get(row, key) == 0 for key in ('climate_on', 'battery_heater_on', 'preconditioning'))
        else:
            eligible = classify_regime(row) == 'l1_charging' or (
                _get(row, 'plugged_in') == 1
                and str(_get(row, 'shift_state') or '').upper() == 'P'
                and str(_get(row, 'charging_state') or '').lower() in {'complete', 'completed'}
                and classify_regime(row) in {'parked', 'cold_soak', 'sleeping'}
            )
        discontinuity = i > 0 and (
            times[i] - times[i-1] > _SPECIALIST_MAX_GAP_S or row['source'] != rows[i-1]['source'])
        unsupported.append(unsupported[-1] + int(not eligible))
        breaks.append(breaks[-1] + int(discontinuity))
    return unsupported, breaks


def build_dataset(model_name: str, *, evaluation_evidence=False, research_history=False):
    spec=MODEL_SPECS[model_name]; horizon=int(spec['horizon'])*60
    cutoff=time.time()-config.TRAIN_LOOKBACK_DAYS*86400
    car_id=db.latest_car_id() or str(config.CAR_ID)
    with db.connect() as con:
        fields=['id', *(field for field in db.TELEMETRY_FIELDS if field != 'raw_json')]
        if research_history:
            from . import historical_evidence
            rows=historical_evidence.select(con,car_id,cutoff,time.time(),fields)
        else:
            rows=con.execute(f"SELECT {','.join(fields)} FROM telemetry WHERE car_id=? AND ts>=? ORDER BY ts,id",
                             (car_id,cutoff)).fetchall()
            if evaluation_evidence and spec.get('regime') in {
                    'parked', 'cold_soak', 'l1_charging', 'preconditioning'}:
                from .event_evidence import exclude_conflicting_motion
                rows = list(exclude_conflicting_motion(rows, con))
    if not rows:
        return ([], [], [], [], []) if evaluation_evidence else ([], [], [], [])
    times=[float(r['ts']) for r in rows]
    X=[]; y=[]; source_ids=[]; source_ts=[]; evidence=[]
    target=spec['target']; tolerance=max(300,horizon*0.25); regime=spec.get('regime')
    barriers = _conditional_window_barriers(regime, rows, times) if evaluation_evidence else None
    sessions = []
    if evaluation_evidence:
        previous = None
        for row in rows:
            context = (row['source'], classify_regime(row))
            if previous is None or previous[0] != context or row['ts'] - previous[1] > 1200:
                session_start = row['ts']
            sessions.append((context[1], session_start))
            previous = context, row['ts']
    for i,row in enumerate(rows):
        if _finite(_get(row,target)) is None: continue
        prev=rows[i-1] if i else None; nxt=rows[i+1] if i+1<len(rows) else None
        if evaluation_evidence:
            if not spec_applicable(spec, row): continue
        elif not _regime_match(regime,row,prev,nxt): continue
        want=times[i]+horizon
        j=bisect.bisect_left(times,want,i+1)
        if j>=len(rows) or times[j]-want>tolerance: continue
        if model_name in {'park_soc_180m', 'precondition_pack_30m'}:
            if times[j]-want > _SPECIALIST_TARGET_LATE_S: continue
            if not _specialist_window_ok(model_name, rows, times, i, j): continue
        if _finite(_get(rows[j],target)) is None: continue
        if barriers is not None:
            unsupported, breaks = barriers
            if unsupported[j+1] != unsupported[i] or breaks[j+1] != breaks[i+1]:
                continue
        # Regime-specific models should not train across an intervening drive, which
        # otherwise makes parked/cold predictions deceptively easy or noisy.
        if barriers is None and regime in {'cold_soak','parked','l1_charging'}:
            target_reg = classify_regime(rows[j]) if evaluation_evidence else classify_regime(
                rows[j], rows[j-1] if j else None, rows[j+1] if j+1<len(rows) else None)
            if regime=='parked' and target_reg not in {'parked','sleeping','cold_soak'}: continue
            if regime=='cold_soak' and target_reg not in {'cold_soak','sleeping','parked'}: continue
            if regime=='l1_charging' and target_reg not in {'l1_charging','parked'}: continue
        h0=bisect.bisect_left(times,times[i]-3600,0,i+1)
        history=rows[h0:i+1]
        X.append(row_to_features(row,V3_FEATURES,history)); y.append(float(rows[j][target])); source_ids.append(int(row['id'])); source_ts.append(float(row['ts']))
        if evaluation_evidence:
            current_regime, session = sessions[i]
            live_evidence=(row['source'] == rows[j]['source'] == 'tessie_api'
                           and (not research_history or all(r['source']=='tessie_api' for r in history)))
            evidence.append((times[j], live_evidence,
                             current_regime, session))
    return (X,y,source_ids,source_ts,evidence) if evaluation_evidence else (X,y,source_ids,source_ts)

def spec_applicable(spec: dict, row) -> bool:
    regime=spec.get('regime') if spec else None
    if not regime:return True
    # v1.4: never present the legacy +30m pack-heating estimate as active
    # during cabin-only preconditioning. A true heater sensor is required.
    if spec.get('target') == 'battery_temp_c' and spec.get('horizon') == 30 and regime == 'preconditioning':
        return _actively_preconditioning(row) and classify_regime(row) == 'preconditioning'
    current=classify_regime(row)
    if regime=='parked':return current in {'parked','sleeping','cold_soak'}
    if regime=='cold_soak':return current=='cold_soak'
    return current==regime
