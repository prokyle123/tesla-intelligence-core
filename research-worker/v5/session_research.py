"""Chronological replay of complete telemetry segments with measured endpoints."""
from collections import defaultdict
import statistics

import worker

DAY = worker.DAY
TYPES = {
    'drive': 'drive-wh-per-mile',
    'charge': 'observed-charge-kw',
    'precondition': 'preconditioning-pack-delta-c',
    'cold_soak': 'cold-soak-pack-delta-c',
}


def outcome(kind, row):
    (start, end, _, _, miles, charge, start_energy, end_energy,
     first_pack, last_pack, *_rest) = row
    if kind == 'drive' and miles and miles >= 1 and start_energy is not None and end_energy is not None:
        value = (end_energy-start_energy)*1000/miles
        return value if 40 <= value <= 1200 else None
    if kind == 'charge' and charge and end-start >= 600:
        value = charge*3600/(end-start)
        return value if .1 <= value <= 250 else None
    if kind in ('precondition','cold_soak') and first_pack is not None and last_pack is not None:
        delta = last_pack-first_pack
        return delta if -35 <= delta <= 35 else None
    return None


def streams(db, kind, now):
    rows = db.execute("""
        SELECT e.start_ts,e.end_ts,s.id,d.id,e.distance_km*0.621371,e.charge_energy_added_kwh,
               s.lifetime_energy_used_kwh,d.lifetime_energy_used_kwh,s.battery_temp_c,d.battery_temp_c,
               s.outside_temp_c,s.battery_level,e.car_id,n.ts,n.id,s.charger_voltage,
               s.charger_actual_current
        FROM vehicle_events e
        JOIN telemetry s ON s.id=(SELECT t.id FROM telemetry t
            WHERE t.car_id=e.car_id AND t.ts=e.start_ts AND t.source='tessie_api' ORDER BY t.id DESC LIMIT 1)
        JOIN telemetry d ON d.id=(SELECT t.id FROM telemetry t
            WHERE t.car_id=e.car_id AND t.ts=e.end_ts AND t.source='tessie_api' ORDER BY t.id DESC LIMIT 1)
        JOIN telemetry n ON n.id=(SELECT t.id FROM telemetry t
            WHERE t.car_id=e.car_id AND t.ts>e.end_ts AND t.ts<=e.end_ts+1200 AND t.source='tessie_api'
            ORDER BY t.ts,t.id LIMIT 1)
        WHERE e.event_type=? AND e.start_ts BETWEEN ? AND ? AND e.end_ts<e.start_ts+86400
          AND json_valid(e.metadata_json)
          AND json_extract(e.metadata_json,'$.telemetry_source')='tessie_api'
          AND s.id<d.id AND d.id<n.id
          AND (
              (?='drive' AND n.shift_state='P' AND n.speed_kmh BETWEEN 0 AND 2) OR
              (?='charge' AND lower(n.charging_state) IN ('complete','disconnected','stopped')) OR
              (?='precondition' AND n.preconditioning=0 AND n.battery_heater_on=0) OR
              (?='cold_soak' AND (n.shift_state IN ('D','R') OR n.climate_on=1 OR n.battery_heater_on=1
                  OR lower(n.charging_state)='charging'))
          )
        ORDER BY e.start_ts DESC LIMIT 1600
    """, (kind, now-180*DAY, now-DAY, kind, kind, kind, kind)).fetchall()
    groups = defaultdict(list)
    for row in reversed(rows):
        actual = outcome(kind, row)
        if actual is None:
            continue
        start, end, source_id = row[:3]
        ambient, soc, car, maturity, maturity_id, voltage, current = row[10:]
        if kind == 'charge':
            regime = 'l1-at-origin' if voltage and 90 <= voltage <= 135 and current and 0 < current <= 16 else 'other-charge'
        else:
            regime = 'session'
        groups[worker.digest(car)[:12]].append(
            (start, end, source_id, maturity, maturity_id, actual, ambient, soc, regime))
    if not groups:
        yield f'session/{TYPES[kind]}', []
    for token, raw in groups.items():
        # The historical baseline uses only sessions closed and observed before issuance.
        # Telemetry IDs add an ingest-order guard against older late rows.
        evidence = []
        history = []
        boundary = 0
        for start, end, source_id, maturity, maturity_id, actual, ambient, soc, regime in raw:
            if start <= boundary:
                continue
            prior = [value for at, event_id, value, condition in history
                     if at < start and event_id < source_id and regime == condition]
            history.append((maturity, maturity_id, actual, regime))
            boundary = end
            if len(prior) < 8:
                continue
            baseline = statistics.median(prior[-60:])
            evidence.append([start, end, maturity, baseline, actual, ambient, soc, False, regime])
        yield f'session/{TYPES[kind]}/{token}', evidence[-600:]
