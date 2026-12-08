import json,sys,math
from pathlib import Path
import numpy as np
import particle
from archive import digest, metrics
from discovery import split,forward,bounds
folder=Path(sys.argv[1])
item=json.loads((folder/'discovery-v7.json').read_text())
evidence=json.loads((folder/'cpu-development-evidence.json').read_text())
train,test=split(item['visits'])
configs={'baseline continued':{},'heat prior capped at 1.5':{'heat_limit':1.5},
         'no charging heat':{'heat_limit':0},'lower process noise':{'process_f':.35},
         'tighter measurement weighting':{'measurement_f':.8},
         'wider measurement weighting':{'measurement_f':1.8},
         'training fitted effective coefficients':{'learned_prior':{'rate':evidence['runs'][1]['report']['point_parameters'][0],
                                                                   'heat':evidence['runs'][1]['report']['point_parameters'][1]}}}
base=next(particle.configurations())
errors={name:[] for name in configs}|{'interruption at issue with baseline posterior':[]}
mass=[]
for v in test:
 rows=v['rows'];i=next(i for i,r in enumerate(rows) if r[0]==v['issue'])
 observations=[[*r,'tessie_api'] for r in rows[:i+1]]
 actual=rows[-1][1]
 for name,overrides in configs.items():
  pred,diag,_,_=particle.simulate({'observations':observations},'level1',6,{**base,**overrides})
  errors[name].append(actual-pred['6']['q'][3])
  if name=='baseline continued':mass.append(diag['heat']['mean'])
 seed=int(digest([particle.POLICY,'level1',observations[0][0]])[:16],16)
 rng=np.random.default_rng(seed)
 state,log,diag=particle.initialize(observations[0],'level1',base,rng)
 timing=particle.timings(None)
 state,log,weights=particle.assimilate(observations,'level1',base,rng,state,log,diag,None,timing)
 pred,_=particle.forecast(observations,6,base,rng,seed,state,weights,None,timing,power_override=0)
 errors['interruption at issue with baseline posterior'].append(actual-pred['6']['q'][3])
result={'ablation_metrics':{k:metrics(v) for k,v in errors.items()},'baseline_mean_inferred_heat':float(np.mean(mass)),
        'fit_visits':len(train),'evaluation_visits':len(test),'evaluation_utc_days':len({int(v['issue']//86400) for v in test})}
for run in evidence['runs']:
 family=run['config']['family'];params=np.array(run['report']['point_parameters'])
 limits=np.asarray(bounds(family))
 J=[]
 for j,(a,b) in enumerate(limits):
  perturb=(b-a)*.002; low=params.copy();high=params.copy()
  high[j]=min(b,high[j]+perturb);low[j]=max(a,low[j]-perturb)
  values=np.vstack([low,high])
  rows=[]
  for v in train:
   output=forward(v,values,family)
   rows.extend((output[1]-output[0])/(high[j]-low[j])*(b-a)/math.sqrt(output.shape[1]))
  J.append(rows)
 result.setdefault('scaled_fit_singular_values',{})[family]=np.linalg.svd(np.array(J).T,compute_uv=False).tolist()
(folder/'warm-bias-ablation.json').write_text(json.dumps(result,indent=2))
print(json.dumps(result))
