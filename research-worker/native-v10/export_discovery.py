"""Build one immutable subset from the original Level 1 development partition."""
import json
import sys
from pathlib import Path

from ghost_tesla_ai import thermal_trajectory as thermal
from ghost_tesla_ai.research_lab import particle, sync
from discovery import POLICY, validate

with sync.ro(sync.ROOT/'particle.sqlite3') as cache:
    parent=cache.execute("SELECT id,data FROM particle_datasets WHERE scope='level1' AND hours=6 ORDER BY received LIMIT 1").fetchone()
    train,_=particle.split(json.loads(parent['data']),'historical')
    visits=[]
    with sync.ro(sync.PRIMARY) as source:
        fields=','.join((*thermal.FIELDS,'raw_json'))
        for visit in train:
            first,issue=visit['observations'][0][0],visit['observations'][-1][0]
            end=visit['targets']['6'][0]
            cars=source.execute("SELECT DISTINCT car_id FROM telemetry WHERE source='tessie_api' AND ts=?",(issue,)).fetchall()
            if len(cars)!=1:
                continue
            data=source.execute(f"""SELECT {fields} FROM telemetry WHERE car_id=? AND source='tessie_api' AND ts BETWEEN ? AND ?
                                  ORDER BY ts,id""",(cars[0][0],first,end)).fetchall()
            result=[]
            for row in data:
                pack,ambient=(thermal.fahrenheit(thermal.number(row[name])) for name in ('battery_temp_c','outside_temp_c'))
                power=thermal.number(row['charge_input_kw'])
                if (not thermal.timestamp_verified(row) or thermal.classify(row)!='passive_level1'
                        or None in (pack,ambient,power) or result and not 0<row['ts']-result[-1][0]<=300):
                    break
                result.append([row['ts'],pack,ambient,power])
            if len(result)==len(data) and result and result[-1][:2]==visit['targets']['6'][:2]:
                visits.append({'issue':issue,'rows':result})
    item={'parent':parent['id'],'policy':POLICY,'visits':visits}
    validate(cache,item)
    encoded=json.dumps(item,separators=(',',':'),sort_keys=True,allow_nan=False)
    if len(encoded)>550000:
        raise ValueError('Cohort exceeds enrolled exchange budget')
    Path(sys.argv[1]).write_text(encoded)
    print('Development-only complete visits:',len(visits),'readings:',sum(len(v['rows']) for v in visits),'bytes:',len(encoded))
