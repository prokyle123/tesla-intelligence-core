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
