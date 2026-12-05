"""Interpret operating evidence for event reconstruction.

The conventional feature contract has its own classifier. Existing artifacts
continue to see the feature definitions they were trained on.
"""
from __future__ import annotations

from bisect import bisect_left

from . import config
from .features import _finite, _get, _truth

HISTORY = "tessie_history"
LIVE = "tessie_api"
OVERLAP_GAP_SECONDS = 600
MOTION_GAP_SECONDS = 480
MOTION_MIN_KM = 0.03
MAX_PLAUSIBLE_KMH = 250
ACTIVE_CHARGE_STATES = {"charging", "starting"}
INACTIVE_CHARGE_STATES = {"disconnected", "complete", "completed", "stopped", "nopower", "no power"}


def exclude_conflicting_motion(rows, connection):
    """Keep historical samples except motion contradicted by live Park brackets."""
    from .thermal_trajectory import timestamp_verified

    live = {}
    for row in rows:
        if row['source'] == LIVE:
            live.setdefault(_get(row, 'car_id'), []).append(row)
    times = {car: [row['ts'] for row in series] for car, series in live.items()}
    verified = {}

    def stationary(row):
        speed = _finite(_get(row, 'speed_kmh'))
        if (str(_get(row, 'shift_state')).upper() != 'P' or speed is None
                or abs(speed) > 2 or str(_get(row, 'state')).lower() not in ('online','awake','charging')):
            return False
        identity = row['id']
        if identity not in verified:
            raw = connection.execute('SELECT ts,raw_json FROM telemetry WHERE id=?',
                                     (identity,)).fetchone()
            verified[identity] = raw is not None and timestamp_verified(raw)
        return verified[identity]

    for row in rows:
        speed = _finite(_get(row, 'speed_kmh'))
        motion = (str(_get(row, 'shift_state')).upper() in ('D', 'R', 'N')
                  or str(_get(row, 'state')).lower() in ('drive', 'driving')
                  or speed is not None and abs(speed) > 2)
        car = _get(row, 'car_id')
        if row['source'] == HISTORY and motion and car in live:
            series = live[car]
            idx = bisect_left(times[car], row['ts'])
            if (0 < idx < len(series) and series[idx]['ts']-series[idx-1]['ts'] <= OVERLAP_GAP_SECONDS
                    and stationary(series[idx-1]) and stationary(series[idx])):
                continue
        yield row


def preferred_observations(rows):
    """Prefer live observations where they cover the same time.

    Retain history in live outages. This chooses evidence for events without
    changing source rows or borrowing individual fields across sources.
    """
    live_times = [row["ts"] for row in rows if row["source"] == LIVE]
    current = None
    for row in rows:
        ts = row["ts"]
        if row["source"] != LIVE:
            index = bisect_left(live_times, ts)
            previous = live_times[index - 1] if index else None
            following = live_times[index] if index < len(live_times) else None
            if any(abs(ts - live) < 0.5 for live in (previous, following) if live is not None):
                continue
            if (row["source"] == HISTORY and previous is not None and following is not None
                    and following - previous <= OVERLAP_GAP_SECONDS):
                continue
        if current is not None and ts <= current["ts"]:
            continue
        current = row
        yield row


def odometer_interval(first, second):
    """Return a plausible distance for a short same-source interval."""
    if not first or not second or first["source"] != second["source"]:
        return None
    elapsed = second["ts"] - first["ts"]
    if not 0 < elapsed <= min(MOTION_GAP_SECONDS, config.EVENT_MAX_GAP_MINUTES * 60):
        return None
    start = _finite(first["odometer_km"])
    end = _finite(second["odometer_km"])
    if start is None or end is None or start <= 0:
        return None
    distance = end - start
    if distance < 0 or distance > MAX_PLAUSIBLE_KMH * elapsed / 3600 + 0.05:
        return None
    return distance


def measured_charge_kw(row):
    values = [_finite(row[field]) for field in ("charger_power_kw", "charge_input_kw")]
    return max((value for value in values if value is not None and value >= 0), default=None)


def classify_event(row, previous=None, following=None):
    state = str(_get(row, "state") or "").strip().lower()
    shift = str(_get(row, "shift_state") or "").strip().upper()
    charging_state = str(_get(row, "charging_state") or "").strip().lower()
    plugged = _finite(row["plugged_in"])
    speed = _finite(row["speed_kmh"])
    power = measured_charge_kw(row)
    distances = [d for d in (odometer_interval(previous, row), odometer_interval(row, following))
                 if d is not None]
    moving = any(distance >= MOTION_MIN_KM for distance in distances)
    stationary = bool(distances) and not moving
    live = row["source"] != HISTORY
    speed_supports_motion = speed is not None and 2 < speed <= MAX_PLAUSIBLE_KMH

    charging = (charging_state in ACTIVE_CHARGE_STATES and plugged != 0
                or charging_state not in INACTIVE_CHARGE_STATES and plugged == 1
                and power is not None and power > 0.15)
    if charging:
        # The imported series often carries stale motion through stationary
        # charging. A real conflict is left out of both event inventories.
        if moving:
            return None
        if not live and speed_supports_motion and not stationary:
            return None
        if live and speed_supports_motion:
            return None
        return "charge"

    if plugged == 1 and moving and speed_supports_motion:
        return None
    if plugged != 1 and (
        moving and (shift != "P" or speed_supports_motion)
        or live and speed_supports_motion and shift != "P" and not stationary
        and (plugged == 0 or shift in {"D", "R"})
    ):
        return "drive"

    # Stale gear or speed cannot establish either driving or parking with no
    # independent stationary evidence.
    if moving or ((speed_supports_motion or shift in {"D", "R", "N"}
                   or state == "driving") and not stationary):
        return None
    if _truth(_get(row, "preconditioning")) or (
        _truth(_get(row, "climate_on")) and _truth(_get(row, "battery_heater_on"))
    ):
        return "precondition"
    outside = _finite(row["outside_temp_c"])
    if outside is not None and outside <= config.COLD_SOAK_THRESHOLD_C:
        return "cold_soak"
    if state == "asleep":
        return "sleep"
    return "park"
