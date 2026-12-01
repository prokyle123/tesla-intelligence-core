"""Model-specific ranges from resolved local forecasts and a fixed historical holdout."""
from dataclasses import replace
from functools import lru_cache
import json
import math
from pathlib import Path

from . import level1_thermal, thermal_outcomes as outcomes, thermal_trajectory as thermal

HOLDOUT = Path(__file__).with_name('thermal_range_holdout_v522.json')
VERSION = '5.2.2'


def window_end(curve, card, label):
    return curve.issued_at + 12*3600 if label == 'coldest12' else card['target_ts']


def charging_card(curve, card, label):
    """Use the charging model's own minimum and timestamp for the 12h window."""
    if curve.level1_fit is None:
        return None
    stamp = card['target_ts']
    if label == 'coldest12':
        candidates = [(curve.project(curve.issued_at + step*900, 'charging_retention')[0], step)
                      for step in range(49)]
        if any(value is None for value, _ in candidates):
            return None
        pack, step = min(candidates)
        stamp = curve.issued_at + step*900
    elif stamp is not None:
        pack, _ = curve.project(stamp, 'charging_retention')
    else:
        return None
    outside, _ = curve.ambient(stamp)
    if pack is None or outside is None:
        return None
    return {'pack_f': round(pack, 1), 'outside_f': round(outside, 1), 'target_ts': stamp,
            'generation': curve.level1_fit.generation, 'model': 'charging_retention'}


def supports_window(curve, row, card, label):
    if curve.model == 'unavailable' or card['pack_f'] is None or card['target_ts'] is None:
        return False
    end = window_end(curve, card, label)
    if end <= curve.issued_at:
        return False
    if curve.observed_state != 'passive_level1':
        return True
    remaining = thermal.number(row['minutes_to_full_charge'])
    # Tesla's estimate begins at the observation, which can predate issuance.
    if remaining is not None and 0 <= remaining and curve.observed_at + remaining*60 <= end:
        return False
    if card['model'] == 'charging_retention':
        fit = curve.level1_fit
        return (fit is not None and fit.heat_f_per_kwh > 0
                and fit.power_min_kw <= curve.level1_power_kw <= fit.power_max_kw)
    return True


def departure_hour(elapsed):
    return math.ceil(elapsed/3600)


def key(vehicle, generation, issue_band, target_band, label):
    return '/'.join((vehicle, generation, issue_band, target_band, label))


@lru_cache(maxsize=1)
def historical_holdout():
    try:
        evidence = json.loads(HOLDOUT.read_text())
        if evidence['version'] == VERSION:
            return evidence
    except (OSError, ValueError, KeyError, TypeError):
        pass
    return {}


def evidence_status(count, days):
    for status, samples, minimum_days in (
            ('DEVELOPING', 10, 7), ('PROVISIONAL', 5, 3), ('EXPERIMENTAL', 3, 2)):
        if count >= samples and days >= minimum_days:
            return status
    return None


def error_envelope(errors):
    ordered = sorted(abs(error) for error in errors)
    # Keep the largest measured miss for small cohorts. With more evidence
    # use a finite-sample upper rank so new outcomes can move the envelope.
    index = len(ordered)-1 if len(ordered) < 20 else min(
        len(ordered)-1, math.ceil(.9*(len(ordered)+1))-1)
    return max(.1, ordered[index])


def prospective(rows, card, label, curve, *, candidate):
    issue_band = outcomes.band(curve.ambient_f)
    target_band = outcomes.band(card['outside_f'])
    end = window_end(curve, card, label)
    matches, errors = [], {}
    for row in rows:
        actual_at = thermal.number(row['actual_at'])
        resolved_at = thermal.number(row['resolved_at'])
        if (row['scenario'] != curve.scenario or row['observed_state'] != curve.observed_state
                or row['label'] != label or row['status'] != 'SCORED'
                or actual_at is None or resolved_at is None
                or not row['issued_at'] < row['window_end'] < curve.issued_at
                or not row['issued_at'] <= actual_at <= resolved_at < curve.issued_at):
            continue
        if label == 'coldest12' and actual_at > row['window_end']:
            continue
        if label == 'departure' and departure_hour(row['window_end']-row['issued_at']) != departure_hour(end-curve.issued_at):
            continue
        telemetry = json.loads(row['telemetry'])
        prior_outside = thermal.fahrenheit(thermal.number(telemetry.get('outside_temp_c')))
        if outcomes.band(prior_outside) != issue_band:
            continue
        recorded = json.loads(row['predictions'])
        name = 'charging_retention' if candidate else 'served'
        generation, forecast = recorded.get(name, (None, None))
        if generation != card['generation']:
            continue
        matched_band = row['band']
        if candidate:
            fit = curve.level1_fit
            power = thermal.number(telemetry.get('charge_input_kw'))
            if power is None or not fit.power_min_kw <= power <= fit.power_max_kw:
                continue
            if label == 'coldest12':
                # Older shadow records used the served minimum for the
                # band. The candidate value alone cannot identify its band.
                matched_band = json.loads(row['weather']).get('charging_minimum_band')
        if matched_band != target_band:
            continue
        actual, forecast = thermal.number(row['actual_f']), thermal.number(forecast)
        if actual is not None and forecast is not None:
            matches.append(row)
            errors[row['id']] = actual-forecast
    selected = list(outcomes.independent(matches))
    return ([errors[row['id']] for row in selected],
            len({int(row['issued_at']//outcomes.DAY) for row in selected}))


def historical_errors(curve, card, label, car):
    if curve.level1_fit is None or card['model'] != 'charging_retention':
        return [], 0, 0
    evidence = historical_holdout()
    lower = curve.level1_fit.trained_through
    upper = evidence.get('as_of', math.inf)
    if not lower <= upper < curve.issued_at:
        return [], 0, 0
    scope = key(level1_thermal.vehicle_key(car), card['generation'],
                outcomes.band(curve.ambient_f), outcomes.band(card['outside_f']), label)
    records = evidence['groups'].get(scope, ())
    selected = [(stamp, error) for stamp, end, error in records
                if lower <= stamp < end <= upper]
    if not selected:
        return [], 0, 0
    # The historical replay has no archived weather. Expand the envelope by
    # the current difference attributable to replacing its ambient fallback.
    fallback = replace(curve, weather=())
    ambient_card = charging_card(fallback, card, label)
    adjustment = abs(card['pack_f']-ambient_card['pack_f'])
    return [error for _, error in selected], len({int(stamp//outcomes.DAY) for stamp, _ in selected}), adjustment


def apply(rows, card, label, curve, row, *, candidate=False):
    if not supports_window(curve, row, card, label):
        return
    if 'unknown' in (outcomes.band(curve.ambient_f), outcomes.band(card['outside_f'])):
        return
    errors, days = prospective(rows, card, label, curve, candidate=candidate)
    historical_count, historical_days, adjustment = 0, 0, 0
    status = evidence_status(len(errors), days)
    source = 'prospective'
    basis = 'Prospective errors from forecasts recorded before their outcomes.'
    prospective_count, prospective_days = len(errors), days
    if status is None:
        history, historical_days, adjustment = historical_errors(curve, card, label, row['car_id'])
        historical_count = len(history)
        if evidence_status(historical_count, historical_days) is None:
            return
        errors, days, status = history, historical_days, 'EXPERIMENTAL'
        source = 'historical'
        basis = 'Historical holdout replay with issue-time ambient and power. Envelope includes the current weather adjustment.'
    width = error_envelope(errors) + adjustment
    center = card['pack_f']
    note = ('Assumes continued Level 1 charging at observed power with heater and climate off.'
            if curve.observed_state == 'passive_level1' else
            'Assumes the observed passive operating state continues.')
    card.update(range_f=[math.floor((center-width)*10+1e-9)/10,
                         math.ceil((center+width)*10-1e-9)/10],
                range_calibrated=False,
                range_evidence={'status': status, 'confidence': 'LOW', 'source': source,
                                'basis': basis, 'scored': len(errors), 'days': days, 'note': note,
                                'generation': card['generation'], 'scenario': curve.scenario,
                                'label': label, 'issue_band': outcomes.band(curve.ambient_f),
                                'target_band': outcomes.band(card['outside_f']),
                                'prospective_scored': prospective_count, 'prospective_days': prospective_days,
                                'historical_scored': historical_count, 'historical_days': historical_days})
