"""GHOST Intelligence V2: read-only, provenance-aware charging and anomaly summaries.
No writes, network or commands. These results are descriptive, not Tesla diagnostics.
"""
import math


def number(v):
    try:
        if v is None or isinstance(v, bool):
            return None
        x = float(v)
        return x if math.isfinite(x) else None
    except (TypeError, ValueError):
        return None


def reasonable(v, low, high):
    x = number(v)
    return x if x is not None and low <= x <= high else None


def observed_power(row, age_seconds):
    """Do not confuse charging input, vehicle pack power, and stationary HVAC load."""
    state = str(row.get('charging_state') or '').strip().lower()
    active = state == 'charging'
    age = number(age_seconds)
    fresh = age is not None and age <= 300
    out = {'charging_state': state or 'unknown', 'charging': active, 'age_sec': age,
           'fresh': fresh, 'input_w': None, 'input_method': None, 'equation': None,
           'pack_w': None, 'pack_method': None, 'ac_crosscheck_w': None,
           'ac_disagreement_pct': None}
    if not active:
        return out
    # Charge input fields originate in the existing GHOST Tesla telemetry;
    # neither is a separate physical wall meter.
    direct = reasonable(row.get('charge_input_kw'), 0.001, 250)
    charger = reasonable(row.get('charger_power_kw'), 0.001, 250)
    volts = reasonable(row.get('charger_voltage'), 60, 1000)
    amps = reasonable(row.get('charger_actual_current'), 0.01, 400)
    vi = round(volts * amps) if volts is not None and amps is not None else None
    out['ac_crosscheck_w'] = vi
    if direct is not None:
        out.update(input_w=round(direct*1000), input_method='reported_charge_input_kw',
                   equation=f"charge_input_kw={direct:.3f} kW × 1000")
    elif charger is not None:
        out.update(input_w=round(charger*1000), input_method='reported_charger_power_kw',
                   equation=f"charger_power_kw={charger:.3f} kW × 1000")
    elif vi is not None:
        out.update(input_w=vi, input_method='estimated_ac_volts_amps',
                   equation=f"{volts:g} V × {amps:g} A = {vi:,} W")
    pack_kw = reasonable(row.get('pack_power_kw'), -400, 400)
    pack_v = reasonable(row.get('pack_voltage_v'), 50, 1000)
    pack_a = reasonable(row.get('pack_current_a'), -1500, 1500)
    if pack_kw is not None:
        out.update(pack_w=round(pack_kw*1000),pack_method='reported_pack_power_kw')
    elif pack_v is not None and pack_a is not None:
        out.update(pack_w=round(pack_v*pack_a),pack_method='estimated_pack_volts_amps')
    if vi is not None and out['input_w'] is not None and out['input_method'] != 'estimated_ac_volts_amps':
        # Comparison can differ across timestamps; use only as a WATCH threshold.
        reported = out['input_w']
        if max(vi,reported) > 500:
            out['ac_disagreement_pct'] = round(abs(vi-reported) / max(vi,reported)*100,1)
    return out


def describe_power(p):
    age=p.get('age_sec')
    age_note = (f" Latest source reading is {int(age)} seconds old."
                if age is not None and age > 300 else
                ' Source age is unknown.' if age is None else '')
    if not p.get('charging'):
        return f"Latest Tesla charging state: {p.get('charging_state','unknown')}. The car is not explicitly reporting active charging, so no current charging wattage is claimed.{age_note}"
    watts = p.get('input_w')
    if watts is None:
        return ('Tesla reports charging, but GHOST has no usable charge-input kW or charger-voltage/current pair to calculate AC charging watts. '
                'Pack electrical power is not a safe substitute for wall charging watts.' + age_note)
    method = p.get('input_method')
    if method == 'estimated_ac_volts_amps':
        result = f"Estimated AC charger input: {watts:,} W ({watts/1000:.2f} kW), calculated as {p['equation']}. This is not a direct wall-meter reading."
    else:
        result = f"Latest GHOST-reported charge input: approximately {watts:,} W ({watts/1000:.2f} kW; {p['equation']}). This is Tesla-derived telemetry, not an independent wall meter."
    pack = p.get('pack_w')
    if pack is not None:
        result += f" Separately, reported net battery-pack electrical power is {pack:+,} W ({p['pack_method']}); sign conventions and vehicle loads can affect this measurement. Do not equate pack power with wall input."
    if method != 'estimated_ac_volts_amps' and p.get('ac_crosscheck_w') is not None:
        result += f" AC volts × amps independently implies about {p['ac_crosscheck_w']:,} W."
    if not p.get('fresh'):
        result += ' CAUTION: this is not confirmed current power;'+age_note
    return result


def anomalies(row, current, power, base=None, winter=None):
    """Rule-based, conservative alerts; no fabricated cause or fault diagnosis."""
    events=[]
    age=number(current.get('age_sec'))
    if age is None or age>600:
        events.append({'severity':'watch','title':'Tesla telemetry stale',
                       'detail':'Recent data are unavailable or more than 10 minutes old; live interpretations may be outdated.'})
        return events
    # Only evaluate live electrical and pack conditions when telemetry is fresh.
    if age>300:
        return events
    if row.get('battery_heater_no_power') == 1:
        events.append({'severity':'watch','title':'Battery heater power unavailable',
                       'detail':'The vehicle reports battery_heater_no_power=1. Check conditions; this is a reported state, not a diagnosis.'})
    if row.get('not_enough_power_to_heat') == 1:
        events.append({'severity':'watch','title':'Insufficient charging heat power reported',
                       'detail':'The vehicle reported not_enough_power_to_heat=1 during this observation.'})
    spread=reasonable(row.get('module_temp_spread_c'),0,100)
    if spread is None:
        mn=number(row.get('module_temp_min_c'));mx=number(row.get('module_temp_max_c'))
        if mn is not None and mx is not None and mx>=mn:
            spread=mx-mn
    if spread is not None and spread*1.8>12:
        events.append({'severity':'watch','title':'Wide battery module-temperature spread',
                       'detail':f'Latest module spread is {spread*1.8:.1f}°F; inspect the pack balance trend, not a fault diagnosis.'})
    elif spread is not None and spread*1.8>6:
        events.append({'severity':'info','title':'Elevated module-temperature spread',
                       'detail':f'Latest module spread is {spread*1.8:.1f}°F; watch for persistence.'})
    if power.get('charging'):
        disagreement=power.get('ac_disagreement_pct')
        if disagreement is not None and disagreement>=30 and power.get('ac_crosscheck_w',0)>=300:
            events.append({'severity':'info','title':'Charging input values differ',
                           'detail':f'Tesla-derived kW and voltage × current differ by ~{disagreement:.0f}%; different reporting times or derivations may explain this.'})
        request=reasonable(row.get('charge_current_request'),1,400)
        actual=reasonable(row.get('charger_actual_current'),0,400)
        if request is not None and request>=8 and actual is not None and actual <= request*0.6 and request-actual>=4:
            events.append({'severity':'info','title':'Actual charge current below request',
                           'detail':f'Charging current is {actual:g} A versus a {request:g} A request; taper or limits may explain it.'})
    return events


def describe_anomalies(items):
    if not items:
        return 'No rule-based anomalies were flagged by the currently available readings. This is not a full vehicle diagnostics test.'
    lines=[f"{str(x.get('severity','info')).upper()}: {x.get('title','Observation')} — {x.get('detail','')}" for x in items[:8]]
    return f"{len(items)} observation(s) in GHOST's current checks:\n" + '\n'.join(lines) + '\nThese are observations, not confirmed fault diagnoses.'
