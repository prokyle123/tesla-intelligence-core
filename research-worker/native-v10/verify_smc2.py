import json, math, sys
from pathlib import Path
import numpy as np
from smc2_development import estimate
root=Path(sys.argv[1])
r=.0659; dt=.08; sigma=.35; noise=.20
rng=np.random.default_rng(101);start=66.; x=start
data=[[0.,start,52.,1.2]]
decay=math.exp(-r*dt)
for k in range(60):
    x=x*decay+(52.+1.2*2./r)*(1-decay)+rng.normal(0,noise*math.sqrt(dt))
    data.append([(k+1)*dt*3600,x+rng.normal(0,sigma),52.,1.2])
grid=np.linspace(0,4,2001); mean=np.full_like(grid,start); var=sigma**2; log=np.zeros_like(grid)
for row in data[1:]:
    mean=mean*decay+(52.+1.2*grid/r)*(1-decay)
    var=decay**2*var+noise**2*dt
    innov=row[1]-mean
    log-=.5*(innov**2/(var+sigma**2)+math.log(2*math.pi*(var+sigma**2)))
    mean+=var/(var+sigma**2)*innov
    var*=sigma**2/(var+sigma**2)
mass=np.exp(log-log.max()); exact=float(grid@mass/mass.sum())
out=estimate(data,outer=160,inner=192,sigma=sigma,process=noise)
value=out['parameter']['mean']; assert abs(value-exact)<.18,(value,exact)
hits=sum(r['accepted_rejuvenations'] for r in out['diagnostics']); assert hits>0
manifest=json.loads((root/'discovery-v7.json').read_text())
actual=estimate(manifest['visits'][0]['rows'][:55],outer=48,inner=96)
result={'scope':'standalone CPU prototype','synthetic_exact_kalman_grid_mean':exact,
        'synthetic_smc2_mean':value,'synthetic_accepted_rejuvenations':hits,
        'first_55_readings_of_first_training_visit':actual}
(root/'smc2-prototype-evidence.json').write_text(json.dumps(result,indent=2))
print('SMC² pseudo-marginal prototype:',value,'versus exact grid',exact,'accepted moves',hits)
