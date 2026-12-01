"""GHOST Weather Intelligence V1 — read-only and deliberately non-causal.

Tesla's *measured* outside/pack temperatures provide the historical weather
comparison. Open-Meteo's existing cached wind/precipitation are forecasts,
never on-vehicle measurements or proof of why a pack temperature changed.
No telemetry writes, vehicle calls, model changes, or safety alert decisions.
"""
from __future__ import annotations

from datetime import datetime, timezone
import json
import math
from pathlib import Path
import sqlite3
import statistics
import time

DB = Path('/var/lib/ghost-tesla-ai/ghost_ai.sqlite3')
PAST_SECONDS = 30 * 86400
MAX_ROWS = 9000


def val(obj):
    if obj is None or isinstance(obj, bool):
        return None
    try:
        f = float(obj)
        return f if math.isfinite(f) else None
    except (ValueError, TypeError):
        return None


def _quoted(identifier):
    return '"' + identifier.replace('"', '""') + '"'


def _context(row):
    return (str(row.get('charging_state') or '').lower(),
            row.get('battery_heater_on'), row.get('climate_on'),
            row.get('preconditioning'), str(row.get('shift_state') or '').upper())


def _parked(row):
    speed = val(row.get('speed_kmh'))
    return str(row.get('shift_state') or '').upper() == 'P' and speed is not None and abs(speed) < 2


def _window(rows, end_index, earliest=35, latest=90):
    """Independent observed endpoints with adequate intervening data coverage."""
    end = rows[end_index]
    best = None
    for start_index in range(end_index - 1, -1, -1):
        start = rows[start_index]
        duration = (end['ts'] - start['ts']) / 60
        if duration > latest:
            break
        if duration < earliest:
            continue
        sample = rows[start_index:end_index + 1]
        if len(sample) < 5 or any(b['ts'] - a['ts'] > 25 * 60 for a, b in zip(sample, sample[1:])):
            continue
        if not all(_parked(r) and _context(r) == _context(end) for r in sample):
            continue
        p0, p1 = val(start.get('battery_temp_c')), val(end.get('battery_temp_c'))
        t0, t1 = val(start.get('outside_temp_c')), val(end.get('outside_temp_c'))
        if any(x is None for x in (p0, p1, t0, t1)):
            continue
        if not (-45 <= p0 <= 95 and -45 <= p1 <= 95 and -55 <= t0 <= 65 and -55 <= t1 <= 65):
            continue
        result = {
            'start_ts': start['ts'], 'end_ts': end['ts'],
            'minutes': round(duration, 1), 'samples': len(sample),
            'pack_delta_f': round((p1 - p0) * 1.8, 1),
            'outside_delta_f': round((t1 - t0) * 1.8, 1),
            'rate_fph': (p1 - p0) * 1.8 * 60 / duration,
            'start_pack_f': p0 * 1.8 + 32,
            'start_outside_f': t0 * 1.8 + 32,
            'state': _context(end),
        }
        if best is None or abs(duration - 60) < abs(best['minutes'] - 60):
            best = result
    return best


def _weather_cache(connection):
    """Locate the existing weather state using read-only schema inspection."""
    tables = [r[0] for r in connection.execute("SELECT name FROM sqlite_master WHERE type='table'")]
    for table in tables:
        columns = [r[1] for r in connection.execute('PRAGMA table_info(' + _quoted(table) + ')')]
        key_col = next((c for c in columns if c.lower() in ('key', 'name')), None)
        value_col = next((c for c in columns if c.lower() in ('payload', 'value', 'value_json', 'data', 'json')), None)
        if not key_col or not value_col:
            continue
        sql = 'SELECT ' + _quoted(value_col) + ' FROM ' + _quoted(table) + ' WHERE ' + _quoted(key_col) + '=? LIMIT 1'
        try:
            row = connection.execute(sql, ('winter_weather',)).fetchone()
            if not row:
                continue
            weather = json.loads(row[0])
            if isinstance(weather, dict):
                return weather
        except (sqlite3.Error, ValueError, TypeError):
            continue
    return {}


def _forecast_now(weather, observed):
    if str(weather.get('source')) != 'Open-Meteo hourly':
        return None
    if val(weather.get('fetched_at')) is None or abs(observed - float(weather['fetched_at'])) > 3600:
        return None
    hours = [x for x in (weather.get('hours') or []) if isinstance(x, dict) and val(x.get('ts')) is not None]
    if not hours:
        return None
    match = min(hours, key=lambda r: abs(r['ts'] - observed))
    if abs(match['ts'] - observed) > 3600:
        return None
    wind, rain = val(match.get('wind_mph')), val(match.get('precip_probability'))
    if wind is None or not 0 <= wind <= 130:
        wind = None
    if rain is None or not 0 <= rain <= 100:
        rain = None
    return {'wind_mph_forecast': round(wind, 1) if wind is not None else None,
            'precip_probability_forecast': round(rain) if rain is not None else None,
            'source': 'Open-Meteo hourly forecast; not onsite measurement'}


def evaluate(db_path=DB, now=None):
    """Compute descriptive context; always fail closed to `unavailable`."""
    now = time.time() if now is None else float(now)
    unavailable = {'status': 'unavailable', 'text': 'Weather comparison not yet available.',
                   'weather_source': 'unavailable', 'action': 'Use the existing verified alerts.'}
    try:
        connection = sqlite3.connect('file:' + str(db_path) + '?mode=ro', uri=True, timeout=3)
        connection.row_factory = sqlite3.Row
        connection.execute('PRAGMA query_only=ON')
        columns = {r[1] for r in connection.execute('PRAGMA table_info(telemetry)')}
        needed = {'ts', 'car_id', 'battery_temp_c', 'outside_temp_c', 'charging_state',
                  'battery_heater_on', 'climate_on', 'preconditioning', 'shift_state', 'speed_kmh'}
        if not needed.issubset(columns):
            return unavailable
        latest = connection.execute('SELECT car_id, ts FROM telemetry ORDER BY ts DESC LIMIT 1').fetchone()
        if not latest or latest['car_id'] is None or val(latest['ts']) is None:
            return unavailable
        age = now - float(latest['ts'])
        if not 0 <= age <= 300:
            return unavailable
        fields = ','.join(_quoted(c) for c in sorted(needed))
        data = connection.execute(
            'SELECT ' + fields + ' FROM telemetry WHERE car_id=? AND ts>=? ORDER BY ts DESC LIMIT ?',
            (latest['car_id'], now - PAST_SECONDS, MAX_ROWS)).fetchall()
        rows = [dict(r) for r in reversed(data)]
        if len(rows) < 5:
            return unavailable
        # Use the most recent verified sequence; no cross-vehicle mixing.
        end_index = len(rows) - 1
        current = _window(rows, end_index)
        if not current:
            return {**unavailable, 'reason': 'No comparable 35–90 minute parked window with unchanged conditions.'}
        observed = current['end_ts']
        wind = _forecast_now(_weather_cache(connection), observed)
        connection.close()

        # One independent historical candidate per UTC day, excluding the
        # current 8 hours. Matching is on state, start pack and start outside.
        best_by_day = {}
        for i, row in enumerate(rows[:-1]):
            if row['ts'] > observed - 8 * 3600:
                continue
            # Reduce dense correlated samples while preserving distinct days.
            if i and int(row['ts'] // 900) == int(rows[i-1]['ts'] // 900):
                continue
            prior = _window(rows, i)
            if not prior or prior['state'] != current['state']:
                continue
            if abs(prior['start_pack_f'] - current['start_pack_f']) > 12:
                continue
            if abs(prior['start_outside_f'] - current['start_outside_f']) > 7:
                continue
            day = datetime.fromtimestamp(prior['start_ts'], timezone.utc).date().isoformat()
            score = (abs(prior['start_outside_f'] - current['start_outside_f']) +
                     .4 * abs(prior['start_pack_f'] - current['start_pack_f']))
            if day not in best_by_day or score < best_by_day[day][0]:
                best_by_day[day] = (score, prior)
        matched = [v[1]['rate_fph'] for v in best_by_day.values()]
        median_rate = round(statistics.median(matched), 2) if len(matched) >= 3 else None
        unusual_vs_limited_history = False
        if median_rate is not None:
            spread = statistics.median(abs(rate - statistics.median(matched)) for rate in matched)
            unusual_vs_limited_history = (current['rate_fph'] < statistics.median(matched) - max(1.5, 3 * 1.4826 * spread)
                                          and current['pack_delta_f'] < -0.5)

        p = current['pack_delta_f']
        a = current['outside_delta_f']
        text = (f"Across {current['samples']} parked readings over {current['minutes']:.0f} minutes, "
                f"the pack changed {p:+.1f}°F while Tesla-reported outside air changed {a:+.1f}°F. "
                'The recorded charging state and heater/climate flags matched; actual power may have varied. '
                'These are time-matched observations, not proof of cause.')
        if p < -0.2 and a < -0.5:
            interpretation = 'Pack and outdoor readings both fell; colder air is a plausible contributing condition, not an established cause.'
        elif p < -0.2:
            interpretation = 'The pack reading fell, but a matching outdoor cooling signal was not established.'
        else:
            interpretation = 'This window does not establish unusual pack cooling.'
        text += ' ' + interpretation
        if wind:
            if wind['wind_mph_forecast'] is not None:
                text += f" Open-Meteo estimated {wind['wind_mph_forecast']:.1f} mph wind near this hour (forecast, not measured at the Tesla)."
            if wind['precip_probability_forecast'] is not None:
                text += f" Forecast precipitation probability was {wind['precip_probability_forecast']}%; this does not establish rainfall."
        if median_rate is not None:
            text += (f" Across {len(matched)} distinct matched prior days, the median pack change was "
                     f"{median_rate:+.2f}°F/h versus {current['rate_fph']:+.2f}°F/h for this observed window. "
                     'This comparison alone is not a fault diagnosis.')
            if unusual_vs_limited_history:
                text += ' This interval cooled faster than the limited matched-day reference; confirm with subsequent readings.'
        else:
            text += f" Only {len(matched)} distinct comparable prior days are available; a weather-matched cooling baseline is still building."
        return {'status': 'ready', 'observed_at': observed,
                'source': 'Tesla telemetry; optional Open-Meteo forecast',
                'weather_source': 'Open-Meteo hourly forecast' if wind else 'Tesla outside-air sensor only',
                'text': text[:1100], 'interpretation': interpretation,
                'samples': current['samples'], 'elapsed_minutes': current['minutes'],
                'pack_delta_f': p, 'outside_delta_f': a,
                'matched_days': len(matched), 'matched_median_fph': median_rate,
                'limited_history_watch': unusual_vs_limited_history,
                'wind_forecast_mph': wind['wind_mph_forecast'] if wind else None,
                'precip_probability_forecast': wind['precip_probability_forecast'] if wind else None,
                'action': ('Review the next readings and charging/heater state; this descriptive weather comparison is not a new alert.'
                           if unusual_vs_limited_history else
                           'Review fresh measurements and existing alerts; no action is justified by weather context alone.')}
    except (OSError, ValueError, TypeError, sqlite3.Error):
        return unavailable
    finally:
        try:
            connection.close()
        except (NameError, sqlite3.Error):
            pass
