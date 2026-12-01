#!/usr/bin/env python3
"""GHOST Pattern Discovery: isolated, read-only telemetry pattern analysis.

No vehicle commands, no writes to the production DB, no third-party dependencies.
Output files go exclusively to the dedicated pattern discovery state directory.
"""

from __future__ import annotations

import argparse
import datetime as dt
import hashlib
import json
import math
import os
from pathlib import Path
import re
import sqlite3
import statistics
import tempfile
import time
import urllib.parse
import urllib.request
from zoneinfo import ZoneInfo

import adaptive


DEFAULT_SOURCE = "/var/lib/ghost-tesla-ai/ghost_ai.sqlite3"
DEFAULT_STATE = "/var/lib/ghost-pattern-discovery"
UTC = dt.timezone.utc


def number(value):
    if value is None or isinstance(value, bool):
        return None
    try:
        n = float(value)
        return n if math.isfinite(n) else None
    except (TypeError, ValueError):
        return None


def timestamp(value):
    n = number(value)
    if n is not None:
        if n > 1e12:
            n /= 1000
        return n if 1_500_000_000 <= n <= 4_100_000_000 else None
    if not isinstance(value, str):
        return None
    try:
        stamp=dt.datetime.fromisoformat(value.replace("Z", "+00:00"))
        return stamp.replace(tzinfo=UTC).timestamp() if stamp.tzinfo is None else stamp.timestamp()
    except ValueError:
        return None


def open_source(path):
    if not Path(path).is_file():
        raise RuntimeError(f"Source SQLite database not found: {path}")
    db = sqlite3.connect(f"file:{path}?mode=ro", uri=True, timeout=3)
    db.row_factory = sqlite3.Row
    db.execute("PRAGMA query_only=ON")
    return db


def table_exists(db, table):
    return bool(db.execute("SELECT 1 FROM sqlite_master WHERE type='table' AND name=?", (table,)).fetchone())


def read_rows(db, table, limit=15000):
    if not table_exists(db, table):
        return []
    # Table names below are hardcoded, never user interpolated.
    rows = db.execute(f"SELECT * FROM {table} ORDER BY id DESC LIMIT ?", (limit,)).fetchall()
    return [dict(x) for x in reversed(rows)]


def is_charging(row):
    state = str(row.get("charging_state") or "").lower()
    return state in {"charging", "starting"} or (
        bool(row.get("plugged_in")) and (number(row.get("charger_power_kw")) or 0) > 0.1
    )


def charging_input(row):
    n = number(row.get("charge_input_kw"))
    if n is not None and n > 0:
        return n, "charge_input_kw"
    v = number(row.get("charger_voltage"))
    a = number(row.get("charger_actual_current"))
    if v is not None and a is not None and v > 0 and a > 0:
        return v*a/1000, "voltage_x_current_estimate"
    n = number(row.get("charger_power_kw"))
    if n is not None and n > 0:
        return n, "charger_power_kw"
    return None, "unknown"


def f_from_c(v):
    n = number(v)
    return round(n*9/5+32, 1) if n is not None else None


def recent_pairs(rows, now=None):
    """Build independently observed charging windows for matching/comparison."""
    now = now or time.time()
    recent = [r for r in rows if timestamp(r.get("ts")) and
              0 <= now-timestamp(r["ts"]) <= 35*86400]
    recent.sort(key=lambda r:timestamp(r["ts"]))
    groups=[]
    group=[]
    for r in recent:
        t=timestamp(r["ts"])
        cur=number(r.get("charger_actual_current"))
        prev=group[-1] if group else None
        old_cur=number(prev.get("charger_actual_current")) if prev else None
        valid=is_charging(r) and cur is not None and cur>0
        contiguous=(prev is not None and valid and old_cur is not None and
                    t-timestamp(prev["ts"]) <= 25*60 and
                    abs(cur-old_cur)<=2)
        if not contiguous and group:
            groups.append(group)
            group=[]
        if valid:group.append(r)
    if group:groups.append(group)
    windows = []
    for group in groups:
        j=0
        while j<len(group)-2:
            a=group[j]
            ta=timestamp(a["ts"])
            target=j+1
            while target<len(group) and timestamp(group[target]["ts"])-ta < 60*60:
                target+=1
            if target>=len(group):break
            b=group[target]
            tb=timestamp(b["ts"])
            minutes=(tb-ta)/60
            va, vb = number(a.get("charger_voltage")), number(b.get("charger_voltage"))
            ca, cb = number(a.get("charger_actual_current")), number(b.get("charger_actual_current"))
            sa, sb = number(a.get("battery_level")), number(b.get("battery_level"))
            if (minutes<=180 and None not in (sa,sb,ca,cb) and min(ca,cb)>0 and
                abs(ca-cb)<=2 and 5<=sa<=92 and sa<=sb<=sa+15 and
                (va is None or vb is None or abs(va-vb)<=10) and
                all((number(r.get("charger_actual_current")) or 0) >= min(ca,cb)-2
                    for r in group[j:target+1])):
                windows.append({
                    "start_ts":ta,"end_ts":tb,"hours":round(minutes/60,2),
                    "soc_start":sa,"soc_end":sb,
                    "gain_pp_per_hour":round((sb-sa)*60/minutes,3),
                    "current_a":round((ca+cb)/2,1),
                    "ambient_f":f_from_c(a.get("outside_temp_c")),
                    "pack_f":f_from_c(a.get("battery_temp_c")),
                    "l1":bool(va is not None and 95<=va<=140 and 0<ca<=20),
                })
            j=target
    return windows


def trip_windows(rows, now=None):
    now=now or time.time()
    recent=[r for r in rows if timestamp(r.get("ts")) and
            0<=now-timestamp(r["ts"])<=35*86400]
    recent.sort(key=lambda r:timestamp(r["ts"]))
    groups=[]
    group=[]
    for r in recent:
        t=timestamp(r["ts"])
        moving=(number(r.get("speed_kmh")) or 0)>=8
        contiguous=group and moving and t-timestamp(group[-1]["ts"])<=20*60
        if not contiguous and group:
            groups.append(group)
            group=[]
        if moving:group.append(r)
    if group:groups.append(group)
    trips=[]
    for group in groups:
        if len(group)<4:continue
        a,b=group[0],group[-1]
        od1,od2=number(a.get("odometer_km")),number(b.get("odometer_km"))
        e1,e2=number(a.get("lifetime_energy_used_kwh")),number(b.get("lifetime_energy_used_kwh"))
        if None in (od1,od2,e1,e2):continue
        distance=od2-od1
        energy=e2-e1
        if distance<8 or energy<=0 or energy>distance:
            continue
        rate=energy*1000/(distance/1.60934)
        if not 70<=rate<=900:continue
        trips.append({"start_ts":timestamp(a["ts"]),"end_ts":timestamp(b["ts"]),
                      "distance_mi":round(distance/1.60934,1),
                      "energy_kwh":round(energy,2),"wh_per_mi":round(rate,1),
                      "outside_f":f_from_c(a.get("outside_temp_c"))})
    return trips


def event(kind, title, severity, evidence, hypothesis, next_check, confidence, anchor=None):
    anchor = anchor or time.time()
    bucket = dt.datetime.fromtimestamp(anchor, UTC).strftime("%Y-%m-%d")
    key = hashlib.sha256(f"{kind}|{bucket}".encode()).hexdigest()[:20]
    return {
        "id":key, "kind":kind, "title":title, "severity":severity,
        "confidence":confidence, "evidence":evidence, "hypothesis":hypothesis,
        "next_check":next_check, "anchor_ts":anchor,
    }


def extract_weather(payload):
    """Only extract explicitly named OUTSIDE weather temperatures, not pack temps."""
    if isinstance(payload, str):
        try: payload = json.loads(payload)
        except (TypeError, ValueError): return []
    collected = []
    keys_f = ("outside_f", "outside_temp_f", "outdoor_temp_f", "ambient_f", "temperature_2m_f", "temp_f")
    keys_c = ("outside_c", "outside_temp_c", "outdoor_temp_c", "ambient_c", "temperature_2m")

    def walk(obj, depth=0, path=""):
        if depth > 6:
            return
        if isinstance(obj, list):
            for it in obj[:30]: walk(it,depth+1,path)
        elif isinstance(obj, dict):
            p = path.lower()
            forecast_context = any(w in p for w in ("forecast","weather","hourly","future"))
            if forecast_context:
                val = next((number(obj[k]) for k in keys_f if k in obj and number(obj[k]) is not None), None)
                if val is None:
                    val = next((f_from_c(obj[k]) for k in keys_c if k in obj and number(obj[k]) is not None),None)
                hrs = next((number(obj[k]) for k in ("hours", "hour", "hours_ahead", "horizon_hours") if k in obj),None)
                if val is not None and -100 < val < 150 and (hrs is None or 0 <= hrs <= 48):
                    collected.append({"hours":hrs,"outside_f":round(val,1),"source":"readiness_snapshot"})
            for k, v in obj.items():
                if isinstance(v,(list,dict)):
                    walk(v,depth+1,path+"/"+str(k))
    walk(payload)
    return collected[:48]


def fetch_gary_forecast(now=None, timeout=7):
    """Optional city-level forecast; never request the Tesla's precise location."""
    now=now or time.time()
    geo_url=("https://geocoding-api.open-meteo.com/v1/search?"+
             urllib.parse.urlencode({"name":"Gary","count":10,"countryCode":"US","format":"json"}))
    with urllib.request.urlopen(geo_url,timeout=timeout) as res:
        geo=json.loads(res.read(25000))
    candidates=[x for x in geo.get("results",[]) if x.get("name","").lower()=="gary"
                and x.get("admin1","").lower()=="indiana" and x.get("country_code")=="US"]
    if not candidates:
        raise ValueError("Gary, Indiana weather location unavailable")
    site=candidates[0]
    params={"latitude":site["latitude"],"longitude":site["longitude"],
            "hourly":"temperature_2m,precipitation_probability,wind_speed_10m",
            "temperature_unit":"fahrenheit","wind_speed_unit":"mph",
            "timezone":"America/Chicago","forecast_days":2}
    url="https://api.open-meteo.com/v1/forecast?"+urllib.parse.urlencode(params)
    with urllib.request.urlopen(url,timeout=timeout) as res:
        payload=json.loads(res.read(120000))
    hourly=payload.get("hourly",{})
    zone=ZoneInfo("America/Chicago")
    points=[]
    for i,t in enumerate(hourly.get("time",[])[:48]):
        try:
            stamp=dt.datetime.fromisoformat(t).replace(tzinfo=zone).timestamp()
            hours=(stamp-now)/3600
            temp=number(hourly.get("temperature_2m",[])[i])
        except (ValueError,TypeError,IndexError):continue
        if temp is not None and 0<=hours<=12:
            points.append({"hours":round(hours,2),"outside_f":round(temp,1),
                           "source":"open_meteo_gary_city"})
    return points


def build_events(rows, snapshots, audits, now=None, external_weather=None):
    now = now or time.time()
    events=[]
    measured = [r for r in rows if timestamp(r.get("ts")) and 0 <= now-timestamp(r["ts"]) <= 86400]
    latest = measured[-1] if measured else (rows[-1] if rows else None)
    windows = recent_pairs(rows,now)
    recent = [w for w in windows if now-w["end_ts"] < 30*3600]
    if recent:
        current=recent[-1]
        baseline=[w for w in windows if w["end_ts"] < current["start_ts"]-3600 and
                  abs(w["current_a"]-current["current_a"]) <= 2 and
                  abs(w["soc_start"]-current["soc_start"]) <= 20 and
                  w["gain_pp_per_hour"] > 0]
        if len(baseline)>=4:
            expected=statistics.median(w["gain_pp_per_hour"] for w in baseline)
            if expected >= .3 and current["gain_pp_per_hour"] <= expected*.65:
                low_pack = current["pack_f"] is not None and current["pack_f"] < 50
                events.append(event(
                    "charge_slowdown", "Charging slower than comparable sessions", "watch",
                    {"current_gain_pp_h":current["gain_pp_per_hour"],
                     "historical_median_gain_pp_h":round(expected,2),
                     "comparison_count":len(baseline),"current_a":current["current_a"],
                     "pack_f":current["pack_f"]},
                    "A cooler battery or auxiliary loads may contribute; this comparison alone cannot prove the cause." if low_pack else
                    "Possible causes include thermal load, interruptions, or variations in charge conditions; this is not a confirmed cause.",
                    "Compare heater flags, incoming power, interruptions and pack temperature during both windows.",
                    "moderate", current["end_ts"]))
    snapshot_weather = extract_weather(snapshots[-1].get("payload_json")) if snapshots else []
    weather = external_weather if external_weather else snapshot_weather
    if latest and weather and timestamp(latest.get("ts")) and now-timestamp(latest["ts"])<2*3600:
        current_f = f_from_c(latest.get("outside_temp_c"))
        ahead = [w for w in weather if w["hours"] is not None and 0 < w["hours"] <= 12]
        min_f = min((w["outside_f"] for w in ahead),default=None)
        if current_f is not None and min_f is not None and current_f-min_f >= 10 and min_f <= 40:
            # Avoid comparing city forecast with a vehicle that is far away.
            if external_weather and external_weather[0].get("outside_f") is not None and abs(current_f-external_weather[0]["outside_f"])>15:
                pass
            else:
                events.append(event(
                    "cold_forecast", "A substantial temperature drop is forecast", "info",
                    {"current_outside_f":current_f,"forecast_min_f":min_f,"horizon_hours":12,
                     "forecast_source":weather[0]["source"],
                     "charging_now":is_charging(latest),
                     "current_pack_f":f_from_c(latest.get("battery_temp_c"))},
                    "Cold conditions can affect battery warming needs and net charging progress, particularly at low Level 1 input power.",
                    "Track pack temperature, AC input and SOC gain as the predicted cold period arrives.",
                    "forecast-dependent",now))
    if len(measured)>5:
        recent_charge=[r for r in measured if r.get("plugged_in") and is_charging(r)]
        if len(recent_charge)>=3:
            low_power=[r for r in recent_charge[-10:] if (charging_input(r)[0] or 0)<.2]
            if len(low_power)>=3:
                events.append(event(
                    "charging_input_drop", "Low input detected while charging", "watch",
                    {"low_power_samples":len(low_power),"recent_charging_samples":len(recent_charge[-10:])},
                    "Charging may have paused or been limited. This is not enough evidence to identify an electrical fault.",
                    "Check input current, charging state and continuity of the next samples.",
                    "moderate",now))
    if latest and snapshots and is_charging(latest):
        snap=snapshots[-1]
        predicted=number(snap.get("predicted_departure_soc"))
        limit=number(latest.get("charge_limit_soc"))
        departure=timestamp(snap.get("departure_ts"))
        snapshot_age=timestamp(snap.get("created_at"))
        if (None not in (predicted,limit,departure,snapshot_age) and
            0<=now-snapshot_age<3*3600 and 1*3600<departure-now<=15*3600 and
            0<=predicted<limit-7):
            events.append(event(
                "departure_charge_gap", "Predicted SOC may miss the charge target", "watch",
                {"predicted_departure_soc":round(predicted,1),
                 "charge_limit_soc":round(limit,1),
                 "hours_to_departure":round((departure-now)/3600,1),
                 "current_soc":number(latest.get("battery_level"))},
                "The existing readiness forecast places departure SOC below the selected charge limit. The user may have intentionally chosen not to reach the limit.",
                "Check the charge schedule, AC input, predicted SOC confidence and whether this target is intentional.",
                "forecast-dependent",now))
    trips=trip_windows(rows,now)
    if trips:
        latest_trip=trips[-1]
        if now-latest_trip["end_ts"]<30*3600:
            older=[t for t in trips[:-1] if
                   abs(t["distance_mi"]-latest_trip["distance_mi"])<=max(5,latest_trip["distance_mi"]*.25)]
            if len(older)>=6:
                base=statistics.median(t["wh_per_mi"] for t in older)
                if latest_trip["wh_per_mi"]>base*1.35:
                    events.append(event(
                        "trip_energy_outlier", "Recent trip used more energy than comparable distances", "info",
                        {"trip_wh_per_mi":latest_trip["wh_per_mi"],
                         "historical_median_wh_per_mi":round(base,1),
                         "comparison_trips":len(older),
                         "distance_mi":latest_trip["distance_mi"],
                         "outside_f":latest_trip["outside_f"]},
                        "Temperature, traffic, speed and climate load are possible factors; none is confirmed by this distance-matched comparison.",
                        "Compare weather, speed profile, HVAC and route before attributing the difference.",
                        "moderate",latest_trip["end_ts"]))
    resolved=[r for r in audits if r.get("status")=="resolved" and
              number(r.get("abs_error")) is not None and r.get("model_name")]
    by_model={}
    for r in resolved:
        name=str(r["model_name"])
        by_model.setdefault(name,[]).append(r)
    for name, items in by_model.items():
        if len(items)<25: continue
        newest_time=timestamp(items[-1].get("resolved_at"))
        if newest_time is None or not (0 <= now-newest_time <= 36*3600): continue
        old=[number(r["abs_error"]) for r in items[:-5] if number(r["abs_error"]) is not None]
        fresh=[number(r["abs_error"]) for r in items[-5:] if number(r["abs_error"]) is not None]
        if len(old)<20 or len(fresh)<5: continue
        base=statistics.median(old)
        new=statistics.median(fresh)
        if new > max(base*2.5,base+1.0) and new>1.0:
            events.append(event(
                "model_residual_"+name, "Prediction errors increased: "+name[:40],"info",
                {"model":name,"historical_median_abs_error":round(base,3),
                 "recent_median_abs_error":round(new,3),"reference_predictions":len(old)},
                "Recent model errors are unusually high compared with the model's own resolved history.",
                "Review new operating conditions and verify the target measurement before drawing conclusions.",
                "moderate",now))
    return events, {"sample_count":len(rows),"recent_sample_count":len(measured),
                    "charging_window_count":len(windows),"weather_points":len(weather),
                    "trip_window_count":len(trips),
                    "weather_source":weather[0]["source"] if weather else "unavailable",
                    "latest_telemetry_ts":timestamp(latest["ts"]) if latest else None,
                    "latest_telemetry_age_minutes":round((now-timestamp(latest["ts"]))/60,1) if latest and timestamp(latest["ts"]) else None}


def init_journal(path):
    db=sqlite3.connect(path)
    db.execute("""CREATE TABLE IF NOT EXISTS discovery (
        id TEXT PRIMARY KEY, kind TEXT NOT NULL, first_seen REAL NOT NULL,
        last_seen REAL NOT NULL, times_seen INTEGER NOT NULL,
        status TEXT NOT NULL, details_json TEXT NOT NULL)""")
    db.commit()
    return db


def record(db, events, now=None):
    now=now or time.time()
    for item in events:
        data=json.dumps(item,sort_keys=True,separators=(",",":"))
        db.execute("""INSERT INTO discovery(id,kind,first_seen,last_seen,times_seen,status,details_json)
          VALUES(?,?,?,?,1,'candidate',?)
          ON CONFLICT(id) DO UPDATE SET last_seen=excluded.last_seen,
             times_seen=discovery.times_seen+1, details_json=excluded.details_json""",
          (item["id"],item["kind"],now,now,data))
    db.commit()


def load_journal(db):
    out=[]
    for row in db.execute("SELECT id,first_seen,last_seen,times_seen,status,details_json FROM discovery ORDER BY last_seen DESC LIMIT 30"):
        v=json.loads(row["details_json"])
        v.update({"first_seen":row["first_seen"],"last_seen":row["last_seen"],
                  "times_seen":row["times_seen"],"status":row["status"]})
        out.append(v)
    return out


def unsupported_qwen_numbers(answer, evidence):
    """Reject new measurements while permitting known IDs and honest rounding.

    Model horizon digits are part of a verified identifier, not a claimed
    measurement. Decimal values may be displayed at lower precision, but a
    made-up percentage, ratio or other number is not permitted.
    """
    sanitized = re.sub(r"\b[EH][1-4]\b", " ", answer)
    allowed = []
    models = []
    for item in evidence:
        for key, value in item["evidence"].items():
            value_number = number(value)
            if value_number is not None:
                allowed.append(value_number)
            if key == "model" and isinstance(value, str):
                models.append(value)
    for model in models:
        # Allow exact verified model identifiers, including embedded horizons.
        sanitized = sanitized.replace(model, " ")
        horizon = re.search(r"_(\d+)m$", model)
        if horizon:
            minutes = re.escape(horizon.group(1))
            sanitized = re.sub(
                rf"(?<!\w){minutes}\s*(?:-|\s)\s*(?:min|minute|minutes)(?!\w)",
                " ", sanitized, flags=re.IGNORECASE,
            )
    # Normalize thousands separators; still inspect numbers attached to units,
    # such as 93kW or 75%, so they cannot evade the guard.
    sanitized = re.sub(r"(?<=\d),(?=\d{3}(?:\D|$))", "", sanitized)
    invalid = []
    for token in re.findall(r"(?<![\w])\d+(?:\.\d+)?", sanitized):
        observed = float(token)
        if "." in token:
            precision = len(token.split(".", 1)[1])
            tolerance = 0.5 * 10 ** (-precision) + 1e-9
        else:
            tolerance = 1e-9
        if not any(abs(observed - v) <= tolerance for v in allowed):
            invalid.append(token)
    return invalid


# GHOST-NARRATIVE-V1: varied, evidence-grounded delivery
NARRATIVE_MODES = (
    "Field note: lead with one observed fact, then its uncertainty in a second sentence. Never open with 'I'm'.",
    "Follow-up: lead with the verified change state. If none is supported, frame this as continued monitoring; finish with a next check.",
    "Practical takeaway: explain why one supported observation matters, then give only essential evidence.",
    "Comparison: contrast truly comparable measurements; if no comparison is justified, explain that limitation.",
    "Investigation: begin with what hasn't been established, then give the strongest observation and next verification.",
    "Brief log: give one to three compact sentences, not a list of every number. Focus on the monitoring priority.",
    "Connection: relate two supplied clues without claiming causation; if no link is supported, keep them separate.",
)

NO_FINDING_BRIEFINGS = (
    "This scan yielded no new qualifying pattern. That does not clear any earlier concerns.",
    "No additional discovery passed the evidence checks this time. A quiet scan is not proof that everything is normal.",
    "There is no new evidence-backed finding to report in this pass. Any prior issues still need their own follow-up.",
    "Nothing newly qualifying appeared in the available evidence. That alone cannot establish recovery or normal operation.",
    "This round produced no new discovery. Existing observations, if any, remain separate from that result.",
)


def narrative_excerpt(text):
    """Recent wording only, not past measurements or new supporting evidence."""
    if not isinstance(text, str):
        return ""
    text = " ".join(text.split())
    text = re.sub(r"\b[EH][1-4]\b", "[reference]", text)
    text = re.sub(r"(?<![A-Za-z])\d+(?:[.,]\d+)*%?", "[value]", text)
    return text[:200]


def read_narrative_memory(path):
    """Use existing latest.json; no new database or background service."""
    try:
        prior = json.loads(path.read_text())
        recent = prior.get("narrative_recent")
        if not isinstance(recent, list):
            recent = ([prior.get("briefing")] if prior.get("qwen_status") == "accepted" else [])
        recent = [item for item in recent if isinstance(item, str) and item.strip()][-4:]
        turn = prior.get("narrative_turn", 0)
        turn = int(turn) + 1 if isinstance(turn, int) and not isinstance(turn, bool) else 1
        return recent, turn
    except (OSError, ValueError, TypeError, KeyError):
        return [], 1


# GHOST-NARRATIVE-V1.1: evidence-based change states
def narrative_change_context(path, current_events):
    """Compare like-for-like evidence snapshots; never infer mechanical causes."""
    try:
        old = json.loads(path.read_text()).get("new_events", [])
        if not isinstance(old, list):
            return []
    except (OSError, ValueError, TypeError):
        return []
    previous = {}
    for event in old[:12]:
        ev = event.get("evidence", {}) if isinstance(event, dict) else {}
        if isinstance(ev, dict) and ev.get("metric") and ev.get("context"):
            previous[(str(ev["metric"]), str(ev["context"]))] = ev
    comparisons = []
    for event in current_events[:4]:
        ev = event.get("evidence", {}) if isinstance(event, dict) else {}
        if not isinstance(ev, dict) or not ev.get("metric") or not ev.get("context"):
            continue
        key = (str(ev["metric"]), str(ev["context"]))
        earlier = previous.get(key)
        status = "no_directly_comparable_prior_event"
        now = number(ev.get("observed"))
        median = number(ev.get("historical_median"))
        if earlier is not None and now is not None and median is not None:
            before = number(earlier.get("observed"))
            previous_median = number(earlier.get("historical_median"))
            sigma = number(ev.get("robust_sigma"))
            previous_sigma = number(earlier.get("robust_sigma"))
            if before is not None and previous_median is not None:
                gap_now = abs(now - median)
                gap_before = abs(before - previous_median)
                noise = max(abs(sigma or 0), abs(previous_sigma or 0))
                material_change = max(2 * noise, 0.05 * abs(median), 0.05)
                if abs(gap_now - gap_before) <= material_change:
                    status = "persistent_without_verified_material_change"
                elif gap_now > gap_before:
                    status = "deviation_grew_in_comparable_context"
                else:
                    recovery_limit = max(3 * noise, 0.10 * abs(median), 0.05)
                    status = ("near_comparable_baseline" if gap_now <= recovery_limit
                              else "deviation_narrowed_but_remains_outside_baseline")
        comparisons.append({"metric": key[0], "context": key[1], "change_state": status})
    return comparisons


def unsupported_anomaly_recovery(answer, evidence):
    """Block normal/recovered claims when current charge-gain evidence is abnormal."""
    active_gain_gap = False
    for item in evidence:
        ev = item.get("evidence", {}) if isinstance(item, dict) else {}
        if not isinstance(ev, dict) or ev.get("metric") != "charge_gain_pph":
            continue
        observed = number(ev.get("observed"))
        median = number(ev.get("historical_median"))
        sigma = number(ev.get("robust_sigma"))
        if observed is None or median is None:
            continue
        if abs(observed - median) > max(3 * abs(sigma or 0), 0.10 * abs(median), 0.05):
            active_gain_gap = True
            break
    if not active_gain_gap:
        return None
    positive = re.compile(
        r"\b(?:return(?:ed|ing)? to|back to|recover(?:ed|ing)? to|"
        r"normaliz(?:ed|ing) to)\s+(?:the\s+)?(?:learned\s+|historical\s+|"
        r"expected\s+)?(?:baseline|normal)\b|"
        r"\b(?:now within|back within)\s+(?:the\s+)?(?:normal|expected)\s+range\b|"
        r"\b(?:anomaly|deviation)\s+(?:is\s+)?resolved\b|"
        r"\bno longer (?:abnormal|deviating)\b", re.IGNORECASE,
    )
    negation = re.compile(
        r"\b(?:not|never|hasn't|isn't|cannot|can't|has not|is not|not yet)\b"
        r".{0,55}\b(?:return|back|recover|normal|resolv)", re.IGNORECASE,
    )
    for sentence in re.split(r"(?<=[.!?])\s+", answer):
        if positive.search(sentence) and not negation.search(sentence):
            return "unsupported_recovery_while_charge_gain_deviates"
    return None


def ask_qwen(events, metadata, timeout=150, prior_context=None, recent_briefings=None, narrative_turn=1, change_context=None):
    if not events:
        return (NO_FINDING_BRIEFINGS[int(narrative_turn) % len(NO_FINDING_BRIEFINGS)], "no_findings")
    evidence=[{"id":"E"+str(i+1),"title":e["title"],"evidence":e["evidence"],
               "hypothesis":e["hypothesis"],"next_check":e["next_check"],
               "confidence":e["confidence"]} for i,e in enumerate(events[:4])]
    task={"evidence":evidence,"telemetry_age_min":metadata.get("latest_telemetry_age_minutes"),
          "prior_context":list(prior_context or [])[:3]}
    task["delivery_style"] = NARRATIVE_MODES[narrative_turn % len(NARRATIVE_MODES)]
    task["evidence_change"] = list(change_context or [])[:4]
    task["recent_wording_to_avoid"] = [
        narrative_excerpt(text) for text in list(recent_briefings or [])[-3:]
    ]
    task["recent_openers_to_avoid"] = [
        " ".join(narrative_excerpt(text).split()[:5])
        for text in list(recent_briefings or [])[-3:]
        if isinstance(text, str) and text.strip()
    ]
    system=("You are GHOST's cautious vehicle telemetry analyst. Use ONLY the supplied facts. "
            "Distinguish measured facts, forecasts and hypotheses. NEVER invent data, causation, "
            "temperatures, rates, future states or safety assurances. Explain the most useful "
            "connections in 2-5 plain sentences. If quoting a number, use only a supplied "
            "evidence value, with at most ordinary decimal rounding. Do not invent a percentage "
            "change, ratio or sample count. Prior context H1-H3 describes previously observed "
            "cases and their FOLLOW-UP OUTCOMES, never established causes. Compare new E1-E4 "
            "with relevant history where supported. Distinguish a recurrence, a return to the "
            "learned baseline, and a genuinely new observation. A prior candidate is not "
            "independent proof. Cite E1/E2 and H1/H2 when relevant. Note missing information. "
            "Do not instruct vehicle controls. Do not repeat raw JSON. No Markdown heading.")
    # GHOST-NARRATIVE-V1: personality alters prose, never evidence or conclusions.
    system += (
        " Speak as GHOST, a calm, technically literate monitoring analyst. "
        "Do not open with repetitive first-person phrases such as 'I'm seeing', "
        "'I'm noting', 'I'm tracking', or 'I'm watching'. "
        "First person can appear later, but evidence-first writing is preferred. "
        "Be attentive and technically literate, without implying consciousness, "
        "feelings, certainty, or a diagnosed fault. Do not start with stock phrases "
        "such as 'Evidence E1 confirms' or 'Measured telemetry shows'. "
        "Vary sentence rhythm and opening; use the supplied delivery_style only "
        "for wording, never as permission to invent a trend or fact. "
        "recent_wording_to_avoid contains redacted former prose, NOT evidence; "
        "do not copy it or infer facts from it. recent_openers_to_avoid contains "
        "prohibited opening wording, not evidence; do not reuse those openings. "
        "When the evidence merely repeats "
        "an earlier observation, make a brief honest follow-up instead of declaring "
        "a new problem. If improvement or worsening is not established, don't claim it. "
        "Prefer 2-4 clear sentences, with only the most useful grounded numbers. "
        "Select a useful main point rather than mechanically listing every E1-E4 item. "
        "The original numerical and causal restrictions remain mandatory."
    )
    # GHOST-NARRATIVE-V1.1: a prior resolved case cannot normalize today's data.
    system += (
        " evidence_change contains code-computed comparisons of matching "
        "metric and context, never mechanical causes. When it says "
        "persistent_without_verified_material_change, give a short follow-up "
        "without reciting the same full numerical inventory again. "
        "Do not call a currently abnormal charging gain a return to baseline "
        "merely because an older historical case had a normal follow-up. "
        "Only describe recovery when present measurements support it. "
        "Do not always begin with 'I'm seeing' or 'I'm watching'; natural "
        "first-person language can appear later in a varied, direct opening. "
        "Describe a true change only if the supplied evidence_change confirms it. "
        "An unpaired context is not proof of a brand-new problem. "
        "Be useful, calm and conversational instead of sounding like a report template."
    )
    model=""
    try:
        with urllib.request.urlopen("http://127.0.0.1:8895/v1/models",timeout=5) as res:
            model=json.loads(res.read(15000))["data"][0]["id"]
    except (OSError,KeyError,ValueError,IndexError,TypeError):
        return ("Qwen endpoint unavailable; the structured findings remain available.","endpoint_unavailable")
    request={"model":model,"messages":[{"role":"system","content":system},
                         {"role":"user","content":json.dumps(task,separators=(",",":"))}],
             "temperature":0.4,"top_p":0.9,"max_tokens":260,"stream":False}
    data=json.dumps(request).encode()
    req=urllib.request.Request("http://127.0.0.1:8895/v1/chat/completions",data=data,
          headers={"Content-Type":"application/json"})
    try:
        with urllib.request.urlopen(req,timeout=timeout) as response:
            output=json.loads(response.read(200000))
        answer=str(output["choices"][0]["message"]["content"]).strip()
        # A model answer is explanatory only and never treated as verified telemetry.
        if not answer or len(answer)>1800:
            raise ValueError("empty_or_long")
        if any(term in answer.lower() for term in ("guaranteed", "definitely caused by", "confirmed electrical fault", "battery failure confirmed", "electrical fire", "100% certain")):
            raise ValueError("unsupported_certainty")
        semantic_issue = unsupported_anomaly_recovery(answer, evidence)
        if semantic_issue:
            raise ValueError(semantic_issue)
        invalid = unsupported_qwen_numbers(answer, evidence)
        if invalid:
            raise ValueError("unsupported_numbers:" + ",".join(invalid[:3]))
        # The model is allowed to omit bracketed references: Qwen3.5 4B often
        # does so even when its short answer is otherwise properly grounded.
        # The engine attaches the provenance label instead of silently discarding it.
        if not re.search(r"\bE[1-4]\b",answer):
            answer += "\nEvidence reviewed: " + ", ".join(e["id"] for e in evidence)
        return answer,"accepted"
    except (OSError, KeyError, ValueError, IndexError, TypeError) as ex:
        reason=str(ex) if isinstance(ex,ValueError) else type(ex).__name__
        return ("Qwen briefing unavailable; the evidence-backed discoveries below remain available.",
                "rejected:"+reason[:55])


def atomic_write(path, document):
    fd,name=tempfile.mkstemp(prefix=".latest-",suffix=".json",dir=str(Path(path).parent))
    try:
        with os.fdopen(fd,"w") as f:
            json.dump(document,f,indent=2,allow_nan=False)
            f.write("\n")
        os.replace(name,path)
    finally:
        if Path(name).exists(): Path(name).unlink()


def main():
    p=argparse.ArgumentParser()
    p.add_argument("--source",default=DEFAULT_SOURCE)
    p.add_argument("--state",default=DEFAULT_STATE)
    p.add_argument("--no-qwen",action="store_true")
    p.add_argument("--no-network",action="store_true",help="use snapshot weather only")
    args=p.parse_args()
    state=Path(args.state)
    state.mkdir(parents=True,exist_ok=True)
    src=open_source(args.source)
    try:
        rows=read_rows(src,"telemetry",16000)
        snapshots=read_rows(src,"readiness_snapshots",10)
        audits=read_rows(src,"prediction_audit",2000)
    finally:
        src.close()
    forecast=[]
    if not args.no_network:
        try: forecast=fetch_gary_forecast()
        except (OSError,ValueError,TimeoutError,KeyError,TypeError):pass
    events,meta=build_events(rows,snapshots,audits,external_weather=forecast)
    previous_cases={"cases":[]}
    try:
        previous_cases=adaptive.prior_cases(state/"adaptive.sqlite3")
        adaptive_events, learning = adaptive.analyze(
            state/"adaptive.sqlite3",recent_pairs(rows),trip_windows(rows),rows,audits)
        # Learned deviations take priority over general reminders in the
        # bounded Qwen request, while existing rule findings are preserved.
        events=adaptive_events+events
    except (sqlite3.Error,ValueError,TypeError,OSError,KeyError) as exc:
        # Keep existing production observations available if the new learner
        # cannot process a particular telemetry schema or state directory.
        learning={"status":"unavailable","error_type":type(exc).__name__,
                  "cases":[],"active_cases":0,"resolved_cases":0}
        print("GHOST ADAPTIVE: unavailable ("+type(exc).__name__+")",flush=True)
    journal=init_journal(str(state/"journal.sqlite3"))
    journal.row_factory=sqlite3.Row
    try:
        # This historical view predates the current scan; it is not a copy
        # of the just-recorded findings.
        previous=load_journal(journal)
        record(journal,events)
        history=load_journal(journal)
    finally:
        journal.close()
    context=adaptive.historical_context(previous_cases,events,previous)
    # GHOST-NARRATIVE-V1: continuity from the last accepted briefings.
    narrative_recent, narrative_turn = read_narrative_memory(state/"latest.json")
    change_context = narrative_change_context(state/"latest.json", events)
    briefing,qwen_status=(ask_qwen(events,meta,prior_context=context, recent_briefings=narrative_recent, narrative_turn=narrative_turn, change_context=change_context) if not args.no_qwen else
              ("Qwen skipped for offline verification. Evidence-backed findings are below.","skipped"))
    document={"ok":True,"generated_at":dt.datetime.now(UTC).isoformat(),
              "mode":"production_adaptive_learning","model_role":"evidence_grounded_hypothesis_assistance",
              "briefing":briefing,"qwen_status":qwen_status,
              "metadata":meta,"new_events":events,
              "journal":history,"learning":learning,"context_retrieved":context}
    # GHOST-NARRATIVE-V1: bounded local wording memory, not model training.
    document["narrative_turn"] = narrative_turn
    document["narrative_change_context"] = change_context
    if qwen_status == "accepted":
        narrative_recent = (narrative_recent + [briefing])[-4:]
    document["narrative_recent"] = narrative_recent
    atomic_write(state/"latest.json",document)
    print(json.dumps({"ok":True,"new_events":len(events),"journal":len(history),
                      "samples":meta["sample_count"],"weather_points":meta["weather_points"],
                      "qwen_used":not args.no_qwen,"learning_status":learning["status"],
                      "learning_active_cases":learning.get("active_cases",0)},sort_keys=True))


if __name__=="__main__":
    main()
