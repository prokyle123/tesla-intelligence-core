import json,sys,time
from pathlib import Path
from discovery import DESIGNS,ITERATIONS,evaluate,iteration
from archive import digest
root=Path(sys.argv[1])
data=json.loads((root/'discovery-v7.json').read_text())
reports=[]
for family,ensemble,block in DESIGNS:
 cfg=dict(family=family,ensemble=ensemble,block=block,seed=707)
 start=time.perf_counter();state=None; timeline=[]
 for i in range(ITERATIONS):
    state=iteration(data,cfg,state)
    timeline.append({'metrics':state['metrics'],'execution':state['execution']})
 report=evaluate(data,cfg,state)
 reports.append({'config':cfg,'iterations':timeline,'report':report,'wall_seconds':time.perf_counter()-start})
 six=report['scores']['6']
 print(cfg, 'training',timeline[0]['metrics']['before'],timeline[-1]['metrics']['after'],
       '6h MAE', {k:round(v['mae_f'],3) for k,v in six.items()},'eki bias',six['eki']['bias_actual_minus_forecast_f'],
       'seconds',reports[-1]['wall_seconds'],flush=True)
(root/'cpu-development-evidence.json').write_text(json.dumps({'data_sha256':digest(data),'runs':reports},indent=2))
