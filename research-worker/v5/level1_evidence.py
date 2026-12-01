"""Direct, gap-bounded Level 1 energy accounting from completed Tessie traces."""
from collections import defaultdict
from contextlib import closing
import math
import sqlite3

import worker

MAX_GAP=300
STOPPED={'complete','completed','disconnected','stopped'}


def measures(samples):
    if len(samples)<6 or samples[-1][1]-samples[0][1]<900:
        return None
    power=[]
    counters=[]
    for _, stamp, _, volts, amps, delivered in samples:
        if not (all(type(value) in (int,float) and math.isfinite(value)
                    for value in (volts,amps,delivered))
                    and 90<=volts<=135 and 0<=amps<=16 and delivered>=0):
            return None
        power.append((stamp,volts*amps/1000))
        counters.append(delivered)
    if any(after<before for before,after in zip(counters,counters[1:])):
        return None
    gross=sum((b-a)*(p+q)/7200 for (a,p),(b,q) in zip(power,power[1:]))
    net=counters[-1]-counters[0]
    if gross<.3 or net<=0:
        return None
    efficiency=net/gross
    # Data outside these limits remains an inventory finding, not a training outcome.
    if not .20<=efficiency<=1.10:
        return None
    return gross, net, efficiency


def closed_sessions(rows):
    previous={}
    active=defaultdict(list)
    for row in rows:
        car,ts,state,*_=row
        mode=(state or '').lower()
        before=previous.get(car)
        continuous=before and 0<ts-before[1]<=MAX_GAP
        if not continuous:
            active.pop(car,None)
        if mode=='charging':
            if car in active:
                active[car].append(row)
            elif continuous and (before[2] or '').lower() in STOPPED:
                active[car]=[row]
        else:
            samples=active.pop(car,[])
            if continuous and mode in STOPPED and samples:
                outcome=measures(samples)
                if outcome:
                    yield worker.digest(str(car))[:12],samples[0][1],samples[-1][1],ts,*outcome
        previous[car]=row


def collect(db, live, now):
    db.execute("""CREATE TABLE IF NOT EXISTS level1_closed_evidence (
       vehicle TEXT NOT NULL, started REAL NOT NULL, ended REAL NOT NULL, observed_closed REAL NOT NULL,
       integrated_ac_kwh REAL NOT NULL, tesla_counter_delta_kwh REAL NOT NULL,
       observed_ratio REAL NOT NULL, PRIMARY KEY(vehicle,started,ended)
    )""")
    with closing(sqlite3.connect(live.as_uri()+'?mode=ro',uri=True,timeout=2)) as source:
        raw=source.execute("""SELECT car_id,ts,charging_state,charger_voltage,charger_actual_current,
                       charge_energy_added_kwh
                       FROM telemetry INDEXED BY idx_telemetry_source_ts
                       WHERE source='tessie_api' AND ts BETWEEN ? AND ? ORDER BY ts LIMIT 50000""",
                           (now-30*worker.DAY,now))
        db.executemany("INSERT OR IGNORE INTO level1_closed_evidence VALUES (?,?,?,?,?,?,?)",
                       closed_sessions(raw))
    db.execute('DELETE FROM level1_closed_evidence WHERE ended<?',(now-365*worker.DAY,))
