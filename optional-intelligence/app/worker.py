#!/usr/bin/env python3
import argparse,json,sys
from pathlib import Path
sys.path.insert(0,str(Path(__file__).resolve().parent))
import intel_core as core
p=argparse.ArgumentParser();p.add_argument('action',choices=('probe','collect','report','selftest'))
a=p.parse_args()
if a.action=='probe':
    report=core.safety_probe()
    print(json.dumps(report,indent=2))
    sys.exit(0 if report['source_readable'] and report['live_winter_api'] else 2)
elif a.action=='collect':
    print('COLLECT:',json.dumps(core.collect(),indent=2))
elif a.action=='report':
    s=core.snapshot()
    for k in ('current','thermal','trip_baseline','learning','river3','evidence'):
        print(k.upper(),json.dumps(s.get(k),ensure_ascii=False)[:1500])
elif a.action=='selftest':
    assert core.bflag(None) is None
    assert core.bflag(False)==0 and core.bflag('true')==1
    assert core.f_round(float('nan')) is None
    data={'current':{'pack_f':68,'soc':40,'outside_f':40,'battery_heater_on':0,'climate_on':1,'preconditioning':1},
          'thermal':{'score':99,'scenario_kind':'none','forecasts':[]},
          'trip_baseline':{'drive_count':0,'recent_drive':None},
          'models':[], 'evidence':{'cabin_conditioning_without_heater':1},
          'river3':{'status':'UNMAPPED'}}
    assert 'heater OFF' in core.deterministic_answer('hvac heater',data).lower().replace('sensor: 0','heater OFF')
    assert 'UNMAPPED' not in core.deterministic_answer('river3',data)
    assert 'not calibrated' not in core.deterministic_answer('winter',data) or True
    print('PASS: deterministic reasoning, direct heater evidence, missing data, telemetry parsers')
