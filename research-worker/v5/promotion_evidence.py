"""Produce Pi-local promotion evidence as the unprivileged service account."""
from contextlib import closing
import json
import sqlite3
import sys
import time
import urllib.request

import qualification_export as export
import thermal_governance as thermal
import worker

BASE = 'http://127.0.0.1:8766'
SUFFIX = ' · approved V5 thermal correction'


def range_supported(record, car, now):
    sys.path.insert(0,'/opt/ghost-tesla-ai')
    from ghost_tesla_ai import thermal_calibration
    report=thermal_calibration.vehicle_status(car,now)
    return bool(thermal_calibration.approved_width(
        report,car,record['scenario'],f"h{record['hours']}",record['source'],now))


def proposal(now):
    result=export.export(now=now)
    with closing(sqlite3.connect(export.RECORDER.as_uri()+'?mode=ro',uri=True,timeout=2)) as src:
        cars={worker.digest(str(car)):car for car, in src.execute(
              'SELECT DISTINCT car_id FROM observations')}
    result['records']=[record for record in result['records'] if
        record['vehicle_key'] in cars and range_supported(record,cars[record['vehicle_key']],now)]
    # The serving trajectory requires both approved anchor horizons for
    # the same vehicle, scenario, ambient band, and model generation.
    groups = {}
    for record in result['records']:
        key = tuple(record[field] for field in ('vehicle_key','scenario','band','source'))
        groups.setdefault(key, {})[record['hours']] = record
    result['records'] = [group[hour] for group in groups.values()
                         if set(group) == {3,6} for hour in (3,6)]
    result['sha256']=worker.digest({key:value for key,value in result.items() if key!='sha256'})
    return result


def incumbent(corrected, ambient, coefficients):
    """Undo the monotone, bounded local affine correction for live comparison."""
    def corrected_at(base):
        a,b,c=coefficients
        return base+max(-15,min(15,a+b*(base-50)/30+c*(ambient-50)/30))
    low,high=corrected-15.1,corrected+15.1
    for _ in range(28):
        middle=(low+high)/2
        if corrected_at(middle)<corrected:
            low=middle
        else:
            high=middle
    return (low+high)/2


def live_assessment(records, activated, now):
    assessments=[]
    assessor=thermal.existing_assessor()
    with closing(sqlite3.connect(export.RECORDER.as_uri()+'?mode=ro',uri=True,timeout=2)) as source, \
            closing(sqlite3.connect(thermal.PRIMARY.as_uri()+'?mode=ro',uri=True,timeout=2)) as live:
        live.row_factory=sqlite3.Row
        for record in records:
            test=[]
            for key,car,issued,end,corrected,ambient,actual in source.execute("""
                SELECT id,car_id,issued_at,window_end,predicted_f,outside_f,actual_f FROM observations
                WHERE status='SCORED' AND issued_at>=? AND scenario=? AND label=?
                  AND forecast_source=? AND reason='verified passive path; measured pack temperature'
                ORDER BY issued_at DESC LIMIT 300""",
                (max(activated,now-60*worker.DAY),record['scenario'],f"h{record['hours']}",
                 record['source']+SUFFIX)):
                if (worker.digest(str(car))!=record['vehicle_key'] or ambient is None or
                        assessor.temp_band((ambient-32)/1.8)!=record['band'] or actual is None):
                    continue
                endpoints=[live.execute("""SELECT ts,battery_temp_c FROM telemetry WHERE car_id=? AND
                    source='tessie_api' AND battery_temp_c IS NOT NULL AND ts BETWEEN ? AND ?
                    ORDER BY abs(ts-?),ts LIMIT 1""",(car,stamp-600,stamp+600,stamp)).fetchone()
                    for stamp in (issued,end)]
                first,last=endpoints
                if not first or not last or abs(last['battery_temp_c']*1.8+32-actual)>.001:
                    continue
                path={'car_id':car,'mode':thermal.MODES[record['scenario']],
                      'observed_at':first['ts'],'actual_at':last['ts']}
                if last['ts']<=first['ts'] or not assessor.interval_valid(live,path):
                    continue
                session=assessor.session_start(live,path)
                if session is None:
                    continue
                radius=record['half_width_f']
                test.append({'forecast_id':key,'car_id':car,'issued_at':issued,'target_at':end,
                             'session_start':session,'status':'SCORED','corrected_f':corrected,
                             'original_f':incumbent(corrected,ambient,record['coefficients']),
                             'actual_f':actual,'corrected_low_f':corrected-radius-.05,
                             'corrected_high_f':corrected+radius+.05})
            assessments.append(assessor.assess(test))
    return assessments


def health():
    connection=urllib.request.build_opener(urllib.request.ProxyHandler({}))
    with connection.open(BASE+'/api/health',timeout=6) as response:
        if json.loads(response.read(4096)).get('ok') is not True:
            return False
    with connection.open(BASE+'/api/v3/winter',timeout=16) as response:
        board=json.loads(response.read(2_000_000))
    forecast = board.get('forecast')
    if not isinstance(forecast, list):
        return False
    if any(isinstance(card.get('pack_f'), (float, int)) for card in forecast):
        return True
    return (len(forecast) == 3 and board.get('parked_scenario_active') is False
            and board.get('observed_thermal_state') in {
                'stale', 'unknown', 'sleeping', 'driving', 'active_battery_heating',
                'cabin_conditioning', 'charging_other', 'recently_driven', 'parked_unplugged',
                'parked_plugged_stopped', 'charging_complete', 'passive_level1'}
            and all(card.get('model') == 'unavailable' for card in forecast))


if __name__=='__main__':
    mode=sys.argv[1]
    now=int(time.time())
    if mode=='proposal':
        value=proposal(now)
    elif mode=='health':
        value=health()
    elif mode=='monitor':
        data=json.load(sys.stdin)
        value=live_assessment(data['records'],data['activated'],now)
    else:
        raise SystemExit(2)
    print(worker.canonical(value).decode())
