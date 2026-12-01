#!/usr/bin/env python3
"""Read-only, privacy-limited Tessie signal evidence for local GHOST Intelligence.

No vehicle commands, no raw_json sent to Qwen, no changes to GHOST SQLite.
A matched historical contrast is descriptive, not a causal diagnosis.
"""
import argparse, json, math, sqlite3, statistics, time
from collections import defaultdict
from datetime import datetime
from pathlib import Path

DB = Path('/var/lib/ghost-tesla-ai/ghost_ai.sqlite3')
GROUPS = {
 'battery': ('battery_level','usable_battery_level','battery_temp_c','module_temp_min_c','module_temp_max_c','module_temp_spread_c','module_min_ambient_delta_c','module_max_ambient_delta_c','pack_ambient_delta_c','energy_remaining_kwh','pack_voltage_v','pack_current_a','pack_current_abs_a','pack_power_kw','battery_heater_on','battery_heater_no_power'),
 'charging': ('charging_state','plugged_in','charge_input_kw','charger_power_kw','charger_voltage','charger_actual_current','charger_pilot_current','charge_current_request','charge_current_request_max','charge_request_gap_a','charge_utilization','charge_limit_soc','charge_energy_added_kwh','charge_port_cold_weather_mode','minutes_to_full_charge','not_enough_power_to_heat'),
 'thermal_hvac': ('climate_on','preconditioning','auto_conditioning_on','inside_temp_c','outside_temp_c','driver_temp_setting_c','hvac_auto_request','climate_keeper_mode','front_defroster_on','rear_defroster_on','defrost_mode','thermal_aux_load','side_mirror_heaters','wiper_blade_heater','steering_wheel_heater'),
 'driving': ('state','shift_state','speed_kmh','power_kw','lifetime_energy_used_kwh','est_range_km','ideal_range_km','rated_range_km'),
 'vehicle': ('sentry_mode','user_present','phantom_drain')
}
PRIVATE={'raw_json','car_id','vin','lat','latitude','lon','longitude','location','access_token','refresh_token','token','address','gps','device_id','ip_address','name','email'}
NUMERIC={'battery_level','usable_battery_level','battery_temp_c','module_temp_min_c','module_temp_max_c','module_temp_spread_c','energy_remaining_kwh','pack_voltage_v','pack_current_a','pack_power_kw','charge_input_kw','charger_power_kw','charger_voltage','charger_actual_current','charger_pilot_current','charge_current_request','charge_utilization','outside_temp_c','inside_temp_c','speed_kmh'}


def value(x):
    if isinstance(x,bool):return None
    try:
        y=float(x)
        return y if math.isfinite(y) else None
    except (TypeError,ValueError):return None

def conn(path=DB):
    db=sqlite3.connect(f'file:{path}?mode=ro',uri=True,timeout=5)
    db.row_factory=sqlite3.Row
    db.execute('PRAGMA query_only=ON')
    db.execute('PRAGMA busy_timeout=2000')
    return db

def distinct_days(rows, key='ts'):
    return len({datetime.fromtimestamp(float(r[key])).strftime('%Y-%m-%d') for r in rows if value(r.get(key)) is not None})

def evaluate(db_path=DB,now=None):
    now=time.time() if now is None else now
    with conn(db_path) as db:
        columns={r['name'] for r in db.execute('PRAGMA table_info(telemetry)')}
        if 'ts' not in columns:raise ValueError('Source telemetry lacks timestamp')
        allowed=[c for names in GROUPS.values() for c in names if c in columns and c not in PRIVATE]
        wanted=['ts']+allowed
        if 'car_id' in columns:wanted.append('car_id') # local-only filter; never published
        q=','.join('"'+k+'"' for k in wanted)
        newest=db.execute(f'SELECT {q} FROM telemetry ORDER BY ts DESC LIMIT 1').fetchone()
        if newest is None:return {'status':'NO_TELEMETRY','coverage':{},'observations':[], 'comparisons':[], 'current':{}}
        latest=dict(newest); car=latest.get('car_id'); age=now-float(latest['ts'])
        params=[now-30*86400]
        where='ts>=?'
        if car is not None and 'car_id' in columns:
            where+=' AND car_id=?';params.append(car)
        # Only a bounded history is read; no raw Tesla JSON, VIN, or location is selected.
        recent=[dict(r) for r in db.execute(f'SELECT {q} FROM telemetry WHERE {where} ORDER BY ts DESC LIMIT 5000',params)]
        coverage={};live={}
        for group,names in GROUPS.items():
            selected=[x for x in names if x in columns]
            active=[x for x in selected if latest.get(x) is not None]
            coverage[group]={'mapped':len(selected),'fresh_values':len(active),'expected':len(names),'fresh_fields':active}
            for field in active:
                data=latest[field]
                if field in NUMERIC:
                    data=value(data)
                    if data is None:continue
                    live[field]=round(data,3)
                elif isinstance(data,(str,int,float,bool)):
                    live[field]=str(data)[:40] if isinstance(data,str) else data
        alerts=[];comparisons=[]
        def add(key,title,description,severity='watch',sample_count=0,days=0):
            alerts.append({'key':key,'title':title,'detail':description,'severity':severity,'samples':sample_count,'days':days})
        if age>600:
            add('telemetry-stale','Tesla source stale',f'The latest Tesla sensor observation is {round(age/60)} minutes old; no current-sensor anomaly is claimed.','watch')
            # Historical trends may be included, but live anomalies require a recent source.
        else:
            # Charging comparison with comparable SOC, voltage, requested amps and climate conditions.
            current_charge=value(latest.get('charge_input_kw'))
            v=value(latest.get('charger_voltage'))
            amps=value(latest.get('charge_current_request'))
            soc=value(latest.get('battery_level'))
            if (str(latest.get('charging_state') or '').lower()=='charging' and
                current_charge is not None and v is not None and amps is not None and soc is not None and amps>=4):
                similar=[]
                for r in recent:
                    if now-float(r['ts'])<6*3600:continue
                    if str(r.get('charging_state') or '').lower()!='charging':continue
                    p=value(r.get('charge_input_kw')); rv=value(r.get('charger_voltage'))
                    ra=value(r.get('charge_current_request')); rs=value(r.get('battery_level'))
                    if any(x is None for x in (p,rv,ra,rs)):continue
                    if not (abs(rv-v)<=25 and abs(ra-amps)<=2 and abs(rs-soc)<=15):continue
                    if p<=0:continue
                    similar.append(r)
                n=distinct_days(similar)
                if len(similar)>=30 and n>=3:
                    med=statistics.median(float(r['charge_input_kw']) for r in similar)
                    comparisons.append({'category':'charging','text':f'At similar charging voltage, requested current and battery SOC, the historical median input was {med*1000:.0f} W across {len(similar)} readings on {n} days; currently {current_charge*1000:.0f} W. This comparison is not a wall-meter efficiency measurement.', 'narrative': 'Charging input is lower than the matched historical median, but this alone does not prove a problem.' if current_charge < 0.8*med else 'Charging input is higher than the matched historical median.' if current_charge > 1.25*med else 'Charging input is broadly consistent with past sessions under similar reported conditions.'})
                    # Persistently low power across distinct timestamps; do not count multiple stale reads.
                    seen=[]
                    for r in recent[:12]:
                        if str(r.get('charging_state') or '').lower()!='charging':continue
                        pr=value(r.get('charge_input_kw'))
                        if pr is None:continue
                        if pr<0.7*med and med-pr>=0.35:seen.append(r)
                    charge_limit=value(latest.get('charge_limit_soc'))
                    far_from_target=charge_limit is None or (charge_limit-soc)>=8
                    if far_from_target and len(seen)>=3 and len({int(float(r['ts'])//60) for r in seen})>=3 and current_charge<0.7*med and med-current_charge>=0.35:
                        add('historical-charge-drop','Charging input below comparable history',f'Current input {current_charge*1000:.0f} W versus comparable median {med*1000:.0f} W; at least three recent observations remain low. Check current limits and charge state before assuming a fault.','warning',len(similar),n)
                else:
                    comparisons.append({'category':'charging','text':f'Charging baseline not established: only {len(similar)} matching historical readings on {n} days; minimum is 30 readings across 3 days.', 'narrative': 'There are not enough comparable charging sessions to judge whether the current power is unusual.'})
            # Sensor disagreement: additional context, use direct module readings only.
            pack=value(latest.get('battery_temp_c'));lo=value(latest.get('module_temp_min_c'));hi=value(latest.get('module_temp_max_c'))
            if pack is not None and lo is not None and hi is not None and lo<=hi:
                discrep=max(lo-pack,pack-hi,0)*1.8
                if discrep>5:
                    checked=[r for r in recent[:10] if r.get('battery_temp_c') is not None and r.get('module_temp_min_c') is not None and r.get('module_temp_max_c') is not None and
                             max(float(r['module_temp_min_c'])-float(r['battery_temp_c']),float(r['battery_temp_c'])-float(r['module_temp_max_c']),0)*1.8>5]
                    if len(checked)>=3:
                        add('module-sensor-consistency','Pack/module sensor inconsistency',f'Pack reading is {discrep:.1f}°F beyond reported module temperature limits on repeated observations. Check sensor mapping before interpreting this as hardware trouble.','watch',len(checked),0)
            # Compare module spread against ambient- and pack-matched stable observations.
            spread=value(latest.get('module_temp_spread_c'))
            outside=value(latest.get('outside_temp_c'))
            if spread is not None and pack is not None and outside is not None:
                matches=[r for r in recent if now-float(r['ts'])>=3*3600 and
                         value(r.get('module_temp_spread_c')) is not None and value(r.get('battery_temp_c')) is not None and value(r.get('outside_temp_c')) is not None and
                         abs(float(r['battery_temp_c'])-pack)<=5 and abs(float(r['outside_temp_c'])-outside)<=5 and
                         r.get('battery_heater_on') is not None and latest.get('battery_heater_on') is not None and
                         int(bool(r.get('battery_heater_on')))==int(bool(latest.get('battery_heater_on')))]
                nd=distinct_days(matches)
                if len(matches)>=60 and nd>=3:
                    median_spread=statistics.median(float(x['module_temp_spread_c']) for x in matches)
                    comparisons.append({'category':'thermal','text':f'Pack-module spread is {spread*1.8:.1f}°F versus {median_spread*1.8:.1f}°F historical median at broadly similar pack/outside temperatures ({len(matches)} readings, {nd} days). This is descriptive.', 'narrative':'The difference between battery-module temperatures is higher than usual at similar conditions; this alone does not establish a fault.' if spread > median_spread+3 else 'Battery-module temperature spread is broadly similar to comparable past conditions.'})
                    if spread-median_spread>=3 and spread>2.0*max(.5,median_spread):
                        repeats=[r for r in recent[:8] if value(r.get('module_temp_spread_c')) is not None and float(r['module_temp_spread_c'])>=spread*.85]
                        if len(repeats)>=3:add('historical-module-spread','Module imbalance above comparable history',f'Spread {spread*1.8:.1f}°F versus matched historical median {median_spread*1.8:.1f}°F; repeated across recent samples. Inspect actual module readings.','warning',len(matches),nd)
            # Trip efficiency, with distance and temperature matching where available.
        tables={r['name'] for r in db.execute("SELECT name FROM sqlite_master WHERE type='table'")}
        if 'vehicle_events' in tables:
            ec={r['name'] for r in db.execute('PRAGMA table_info(vehicle_events)')}
            want={'event_type','start_ts','distance_km','wh_per_mile','avg_outside_c','duration_min'}
            if want<=ec:
                ev=[dict(r) for r in db.execute('''SELECT event_type,start_ts,distance_km,wh_per_mile,avg_outside_c,duration_min
                      FROM vehicle_events WHERE event_type='drive' AND start_ts>=? ORDER BY start_ts DESC LIMIT 800''',(now-60*86400,))]
                usable=[e for e in ev if value(e['wh_per_mile']) is not None and 70<=float(e['wh_per_mile'])<=1500 and value(e['distance_km']) is not None and float(e['distance_km'])>=3]
                if usable:
                    test=usable[0]; base=[e for e in usable[1:] if abs(float(e['distance_km'])-float(test['distance_km']))<=max(2, .20*float(test['distance_km'])) and
                      (value(e['avg_outside_c']) is None or value(test['avg_outside_c']) is None or abs(float(e['avg_outside_c'])-float(test['avg_outside_c']))<=5)]
                    nd=distinct_days(base,'start_ts')
                    if len(base)>=8 and nd>=3:
                        median=statistics.median(float(e['wh_per_mile']) for e in base)
                        recent_wh=float(test['wh_per_mile'])
                        comparisons.append({'category':'trip','text':f'Latest completed drive used {recent_wh:.0f} Wh/mi versus {median:.0f} Wh/mi across {len(base)} distance/weather-matched previous drives on {nd} days; speed, route, traffic and HVAC were not matched.', 'narrative':'The latest drive appears more energy-intensive than past drives of similar length in comparable outdoor temperatures. Traffic, speed, route and HVAC remain possible explanations.' if recent_wh>1.35*median else 'The latest drive appears broadly similar in efficiency to comparable historical drives.'})
                        if now-float(test['start_ts'])<=24*3600 and recent_wh>1.4*median and recent_wh-median>100:
                            add('historical-trip-energy','Recent drive unusually energy intensive',f'{recent_wh:.0f} Wh/mi versus comparable {median:.0f} Wh/mi; no cause assigned without matching traffic, route and HVAC.','watch',len(base),nd)
        return {'status':'OK' if age<600 else 'STALE', 'sample_age_sec':round(age),
                'coverage':coverage,'mapped_fields':len(allowed),'live_fields':len(live),
                'current':live,'comparisons':comparisons[:6],'observations':alerts[:6],
                'privacy':'Curated Tesla fields only. No raw_json, VIN, precise GPS, address or tokens are read or returned.'}

def qwen_context(evidence,question=None):
    """Bounded facts for a tiny local model; never return all raw samples."""
    q=(question or '').lower()
    obs=evidence.get('observations',[])[:2]
    comparisons=evidence.get('comparisons',[])[:2]
    signal=evidence.get('current',{})
    if any(w in q for w in ('charging','watt','current','amps','voltage')):
        fields=GROUPS['charging']+('pack_power_kw','pack_voltage_v','pack_current_a')
    elif any(w in q for w in ('temperature','thermal','heat','hvac','cool','battery')):
        fields=GROUPS['battery']+GROUPS['thermal_hvac']
    elif any(w in q for w in ('sentry','user present','occupancy','phantom drain')):
        fields=GROUPS['vehicle']
    elif any(w in q for w in ('drive','trip','efficiency','commute')):
        fields=GROUPS['driving']+('battery_level','outside_temp_c')
    else:
        fields=('battery_level','battery_temp_c','outside_temp_c','charging_state','charge_input_kw','battery_heater_on','climate_on','module_temp_spread_c','speed_kmh')
    cur={k:signal[k] for k in fields if k in signal}
    return {'observations':obs,'historical':comparisons,'current_signals':dict(list(cur.items())[:18]),'mapped':evidence.get('mapped_fields'),'available':evidence.get('live_fields')}

def main():
    ap=argparse.ArgumentParser(description='Read-only GHOST Tessie sensor audit')
    ap.add_argument('action',choices=['report','selftest'],nargs='?',default='report')
    ap.add_argument('--db',default=str(DB))
    args=ap.parse_args()
    if args.action=='selftest':
        assert value(None) is None and value('nan') is None and value('1.3')==1.3
        assert set(PRIVATE).isdisjoint(set(k for keys in GROUPS.values() for k in keys))
        assert len(set(k for keys in GROUPS.values() for k in keys))>=55
        print('SELFTEST PASS: data normalization, privacy whitelist, sensor groups')
        return
    r=evaluate(Path(args.db))
    print('=== GHOST TESSIE SENSOR INTELLIGENCE (READ ONLY) ===')
    print('Mapped:',r.get('mapped_fields'),'Fresh fields:',r.get('live_fields'),'Source age:',r.get('sample_age_sec'),'seconds')
    for name,v in r.get('coverage',{}).items():
        print(f"{name}: {v['fresh_values']}/{v['mapped']} present; {v['expected']} target mappings")
        print('  Available:', ', '.join(v['fresh_fields']) or 'none')
    print('\nHISTORICAL COMPARISONS')
    for comp in r.get('comparisons',[]):print('-',comp['text'])
    print('\nEVIDENCE-BASED ANOMALIES')
    for a in r.get('observations',[]):print('-',a['title'],':',a['detail'])
    if not r.get('observations'):print('No qualifying anomalies from available comparisons; not a complete vehicle diagnostic.')
    print('\n',r.get('privacy'))
    print('NO SOURCE WRITES. NO TRAINING. NO NEW VEHICLE COMMANDS.')

if __name__=='__main__':main()
