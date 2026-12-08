"""A common, local temperature trajectory for Winter Readiness and departure."""
from bisect import bisect_right
from dataclasses import dataclass
import json
import math

from . import db, level1_thermal as level1, thermal_recovery as recovery
from .tessie_source import source_timestamp

MAX_AGE = 600
MAX_GAP = 300
HORIZON = 36 * 3600
PASSIVE = {
    'parked_unplugged': ('unplugged_passive', 'parked_conditional'),
    'parked_plugged_stopped': ('stopped_passive', 'parked_stopped_passive'),
    'charging_complete': ('charge_complete_passive', 'parked_charge_complete_passive'),
    'passive_level1': ('charging_passive', 'parked_charging_passive'),
}
COOLING = frozenset(PASSIVE) - {'passive_level1'}
HEAT_FLAGS = ('battery_heater_on', 'preconditioning', 'climate_on')
UNAVAILABLE_REASONS = {
    'stale': 'A fresh vehicle sample is required for a pack forecast.',
    'sleeping': 'The vehicle is asleep. A pack forecast requires fresh, verified parked telemetry.',
    'driving': 'The vehicle is driving. The passive pack model requires a verified parked state.',
    'active_battery_heating': 'Battery heating is active and has no qualified forecast for this state.',
    'cabin_conditioning': 'Cabin conditioning is active and has no qualified forecast for this state.',
    'charging_other': 'The current charging state has no qualified pack forecast.',
    'unknown': 'The current vehicle state or its source timestamp could not be verified for a pack forecast.',
}
FIELDS = ('ts', 'source', 'state', 'speed_kmh', 'shift_state', 'plugged_in',
          'charging_state', 'charger_power_kw', 'charge_input_kw', 'charger_voltage',
          'battery_level', 'charge_limit_soc', 'battery_temp_c', 'outside_temp_c',
          'module_temp_spread_c', *HEAT_FLAGS)


def number(value):
    try:
        value = float(value)
        return value if math.isfinite(value) else None
    except (ValueError, TypeError):
        return None


def fahrenheit(celsius):
    return None if celsius is None else celsius * 1.8 + 32


def timestamp_verified(row):
    try:
        raw = json.loads(row['raw_json'])
        observed = source_timestamp(raw['state'])
        stored = number(row['ts'])
        return observed is not None and stored is not None and abs(observed - stored) < .01
    except (KeyError, IndexError, TypeError, ValueError):
        return False


def classify(row, now=None, *, research_history=False):
    """Return the observed state. A passive label requires explicit corroboration."""
    stamp = number(row['ts'])
    if stamp is None or (now is not None and not -30 <= now - stamp <= MAX_AGE):
        return 'stale'
    if row['source'] != 'tessie_api' and not (research_history and row['source']=='tessie_history'):
        return 'unknown'
    state = str(row['state'] or '').strip().lower()
    shift = str(row['shift_state'] or '').strip().upper()
    speed = number(row['speed_kmh'])
    if state in ('asleep', 'sleeping'):
        return 'sleeping'
    if state in ('drive', 'driving') or shift in ('D', 'R') or (speed is not None and abs(speed) > 2):
        return 'driving'
    if state not in ('awake', 'online', 'charging') or shift != 'P' or speed is None:
        return 'unknown'
    if row['battery_heater_on'] == 1:
        return 'active_battery_heating'
    if row['preconditioning'] == 1 or row['climate_on'] == 1:
        return 'cabin_conditioning'
    if any(row[key] != 0 for key in HEAT_FLAGS):
        return 'unknown'
    powers = [number(row[key]) for key in ('charger_power_kw', 'charge_input_kw')]
    plugged = row['plugged_in']
    charge = str(row['charging_state'] or '').strip().lower()
    if plugged == 1 and charge == 'charging':
        voltage = number(row['charger_voltage'])
        if voltage is not None and 90 <= voltage <= 135 and all(
                power is not None and .15 < power <= 2 for power in powers):
            return 'passive_level1'
        return 'charging_other'
    if any(power is None or abs(power) > .15 for power in powers):
        return 'unknown'
    if plugged == 1 and charge == 'stopped':
        return 'parked_plugged_stopped'
    if plugged == 1 and charge in ('complete', 'completed'):
        level, limit = number(row['battery_level']), number(row['charge_limit_soc'])
        if level is not None and limit is not None and 0 <= level <= 100 and 50 <= limit <= 100 and abs(level-limit) <= 1.5:
            return 'charging_complete'
    if plugged == 0 and charge == 'disconnected':
        return 'parked_unplugged'
    return 'unknown'


def recent_drive(row, con):
    """Keep legacy desktop passive exchange out of the local recovery regime."""
    state = classify(row)
    age = recovery.drive_age(row,con) if state in PASSIVE else None
    report = recovery.load(str(row['car_id']),state,int(row['ts']//60)) if age is not None else None
    return age is not None and age < recovery.tracking_hours(report)


def historical_rate(events, now):
    """Candidate prior from completed historical park events, never future rows.

    Event aggregates may span several parked regimes. The prior is evaluated
    against persistence on state-verified prospective windows.
    """
    rates = []
    for row in events:
        start, end, pack, final, ambient = (number(row[key]) for key in
            ('start_ts', 'end_ts', 'start_pack_c', 'end_pack_c', 'avg_outside_c'))
        if None in (start, end, pack, final, ambient) or end >= now or end-start < 1800:
            continue
        if pack-ambient <= .8 or final-ambient <= .15 or final >= pack:
            continue
        rate = -math.log((final-ambient)/(pack-ambient))/((end-start)/3600)
        if .002 < rate < 1.5:
            rates.append(rate)
    if not rates:
        return None, 0
    import statistics
    return round(statistics.median(rates), 4), len(rates)


def retention(now, car):
    # Weekly training generations give prospective comparison a stable target.
    cutoff = math.floor(now / 604800) * 604800
    with db.connect() as con:
        events = con.execute("""
            SELECT start_ts,end_ts,start_pack_c,end_pack_c,avg_outside_c
            FROM vehicle_events WHERE car_id=? AND start_ts>=? AND end_ts<?
            AND event_type='cold_soak'
        """, (car, cutoff-60*86400, cutoff)).fetchall()
    return historical_rate(events, cutoff)


@dataclass
class Trajectory:
    issued_at: float
    observed_at: float
    observed_state: str
    scenario: str
    mode: str
    pack_f: float | None
    ambient_f: float | None
    weather: tuple
    retention_rate: float | None
    retention_samples: int
    model: str
    generation: str
    source: str
    correction: tuple = ()
    level1_fit: level1.Fit | None = None
    level1_power_kw: float | None = None
    level1_selection: dict | None = None
    recovery_context: dict | None = None

    @property
    def retention_generation(self):
        return None if self.retention_rate is None else f'5.1-retention-{self.retention_rate:.4f}'

    def serving_at(self, stamp):
        if self.model == 'recovery' and self.recovery_context['supported_hours'] < (stamp-self.issued_at)/3600:
            return self.model, self.generation, self.source+' · pack persistence after the measured recovery horizon'
        if self.model == 'charging_retention' and stamp > self.issued_at+level1.HORIZON_HOURS*3600:
            return 'persistence', '5.1-persistence', 'Pack persistence beyond the validated Level 1 horizon'
        return self.model, self.generation, self.source

    def ambient(self, stamp):
        points = self.weather
        after = bisect_right(points, (stamp, math.inf))
        if after and points[after-1][0] == stamp:
            return points[after-1][1], True
        if 0 < after < len(points):
            left, right = points[after-1], points[after]
            if right[0]-left[0] <= 10800:
                fraction = (stamp-left[0])/(right[0]-left[0])
                return left[1]+fraction*(right[1]-left[1]), True
        return self.ambient_f, False

    def project(self, stamp, model=None):
        model = model or self.serving_at(stamp)[0]
        if model == 'unavailable' or not self.issued_at <= stamp <= self.issued_at + HORIZON:
            return None, False
        if model in ('persistence','recovery_persistence'):
            return self.pack_f, False
        hours = (stamp-self.issued_at)/3600
        if model == 'recovery':
            context = self.recovery_context
            rate, heat, transient, decay = context['parameters']
            value, used = self.pack_f, False
            cursor = self.issued_at
            recovery_end = min(stamp,self.issued_at+context['supported_hours']*3600)
            while cursor < recovery_end:
                end = min(recovery_end, cursor+900)
                duration = (end-cursor)/3600
                ambient, covered = self.ambient((end+cursor)/2)
                value = ambient+(value-ambient)*math.exp(-rate*duration)
                charge_end = min(end,context['charge_until']) if context['charge_until'] is not None else end
                if charge_end > cursor:
                    value += (heat*context['power_kw']*level1.response(rate,(charge_end-cursor)/3600)
                              * math.exp(-rate*(end-charge_end)/3600))
                age = context['elapsed_hours']+(cursor-self.issued_at)/3600
                source = transient*math.exp(-age/decay)
                # Integrate the decaying heat term against the same thermal loss.
                value += source*recovery.transient_response(rate,decay,duration)
                used |= covered
                cursor = end
            return value, used
        if model == 'charging_retention' and (
                self.level1_fit is None or self.level1_power_kw is None or hours > level1.HORIZON_HOURS):
            return None, False
        if self.retention_rate is None or self.ambient_f is None:
            return None, False
        value, used = self.pack_f, False
        cursor = self.issued_at
        while cursor < stamp:
            # An issue-aligned, piecewise-constant ambient forcing makes
            # fractional departures and integer horizons share one curve.
            delta = min(900, stamp-cursor)
            ambient, covered = self.ambient(cursor+450)
            value = ambient+(value-ambient)*math.exp(-self.retention_rate*delta/3600)
            used |= covered
            cursor += delta
        if model == 'charging_retention':
            value += (self.level1_fit.heat_f_per_kwh * self.level1_power_kw
                      * level1.response(self.retention_rate, hours))
        if model == 'approved_retention':
            elapsed = (stamp-self.issued_at)/3600
            for (left, first), (right, last) in zip(self.correction, self.correction[1:]):
                if left <= elapsed <= right:
                    value += first+(last-first)*(elapsed-left)/(right-left)
                    break
        return value, used

    def weather_coverage(self, stamp):
        elapsed = stamp-self.issued_at
        if elapsed <= 0:
            return 0
        covered = sum(min(900, elapsed-offset) for offset in range(0, math.ceil(elapsed), 900)
                      if self.ambient(self.issued_at+offset+450)[1])
        return covered/elapsed

    def card(self, hours):
        stamp = self.issued_at+hours*3600
        projected, used = self.project(stamp)
        ambient, _ = self.ambient(stamp)
        physics, _ = self.project(stamp, 'retention') if self.model != 'unavailable' else (None, False)
        pack = None if projected is None else round(projected, 1)
        outside = None if ambient is None else round(ambient, 1)
        model, generation, source = self.serving_at(stamp)
        card = dict(hours=hours, target_ts=stamp, pack_f=pack, outside_f=outside,
                    margin_f=None if pack is None or outside is None else round(pack-outside, 1),
                    delta_from_now_f=None if pack is None else round(pack-round(self.pack_f, 1), 1),
                    source=source, prediction_mode=self.mode, model=model, generation=generation,
                    physics_pack_f=None if physics is None else round(physics, 1),
                    range_f=None, range_evidence=None, range_calibrated=False, weather_used=used,
                    weather_coverage=round(self.weather_coverage(stamp),3))
        if self.recovery_context is not None:
            card['recovery'] = {'minutes_since_park':round(self.recovery_context['elapsed_hours']*60,1),
                                'cohort':self.recovery_context['cohort'],
                                'support_hours':self.recovery_context['supported_hours'],
                                'within_historical_horizon':0 < hours <= self.recovery_context['supported_hours']}
        if self.observed_state == 'passive_level1':
            charging, charging_weather = self.project(stamp, 'charging_retention')
            card['charging_model'] = {
                'candidate_pack_f': None if charging is None else round(charging, 1),
                'candidate_generation': self.level1_fit.generation if self.level1_fit else None,
                'weather_used': charging_weather,
                'charging_heat_contribution_f': None if charging is None else round(charging-physics, 1),
            }
            if model == 'charging_retention':
                card['charging_heat_contribution_f'] = card['charging_model']['charging_heat_contribution_f']
        return card


def build(row, now, hourly, *, prefer_persistence=False, recovery_only=False):
    state = classify(row, now)
    if state != 'stale' and not timestamp_verified(row):
        state = 'unknown'
    scenario, mode = PASSIVE.get(state, ('none', 'unavailable'))
    pack = fahrenheit(number(row['battery_temp_c']))
    ambient = fahrenheit(number(row['outside_temp_c']))
    points = {now: ambient} if ambient is not None else {}
    for item in hourly or ():
        stamp, temp = number(item.get('ts')), number(item.get('temp_f'))
        if stamp is not None and temp is not None and now < stamp <= now+HORIZON+3600 and -100 <= temp <= 140:
            points[stamp] = temp
    if state in PASSIVE and pack is not None:
        with db.connect() as con:
            age = recovery.drive_age(row,con)
            continuous = recovery.continuous_issue(con,row,state) if age is not None else False
        if age is not None:
            report = recovery.load(str(row['car_id']),state,int(now//60))
            power_kw = number(row['charge_input_kw']) if state == 'passive_level1' else 0.
            params = report['parameters'] if report else None
            # The regime window follows the measured decay or the short measured
            # stabilization window when evidence supports only a point fallback.
            tracking = recovery.tracking_hours(report)
            if age < tracking:
                eligible = continuous and recovery.qualified(report,pack,ambient,power_kw)
                model = ('recovery' if eligible and report['selected']=='recovery'
                         and not prefer_persistence else 'recovery_persistence')
                cohort = report['dataset'] if eligible else None
                supported = max(map(float,report['evaluation'])) if eligible else 0.
                remaining = number(dict(row).get('minutes_to_full_charge')) if power_kw else None
                charge_until = row['ts']+60*remaining if remaining is not None and remaining>=0 else None
                context = {'elapsed_hours':age+max(0,now-row['ts'])/3600,'parameters':params,
                           'power_kw':power_kw,'charge_until':charge_until,'cohort':cohort,
                           'supported_hours':supported}
                source = ('Post-drive thermal recovery from verified historical visits'
                          if model=='recovery' else 'Post-drive pack persistence while thermal recovery is uncertain')
                generation = model+'-v1'+('/'+cohort[:12] if cohort else '')
                return Trajectory(now,row['ts'],state,'recovery_'+scenario,'post_drive_recovery',pack,ambient,
                                  tuple(sorted(points.items())),None,0,model,generation,source,
                                  recovery_context=context)
    if recovery_only:
        return None
    fit, power = None, None
    if state == 'passive_level1' and pack is not None and ambient is not None:
        fit = level1.load(row['car_id'], now)
    if fit is not None:
        power = number(row['charge_input_kw'])
        # Freeze the passive baseline with the heat coefficient so the same
        # generation can accrue prospective evidence.
        k, count = fit.retention_rate, fit.retention_events
    else:
        k, count = retention(now, row['car_id']) if state in PASSIVE and pack is not None else (None, 0)
    model, generation = 'unavailable', '5.1'
    source = UNAVAILABLE_REASONS.get(state, 'The current verified sample has no pack temperature.')
    if state in PASSIVE and pack is not None:
        model, generation = 'persistence', '5.1-persistence'
        source = 'Pack persistence for '+scenario.replace('_', ' ')
        if k is not None and ambient is not None and not prefer_persistence and state in COOLING:
            model, generation = 'retention', f'5.1-retention-{k:.4f}'
            source = 'Learned passive retention for '+scenario.replace('_', ' ')+f' ({generation})'
    return Trajectory(now, row['ts'], state, scenario, mode, pack, ambient,
                      tuple(sorted(points.items())), k, count, model, generation, source,
                      level1_fit=fit, level1_power_kw=power)
