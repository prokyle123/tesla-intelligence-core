"""Shadow-only bootstrap SMC for passive battery temperature, in °F."""
import math
import statistics
import time

if __package__:
    from . import archive, archive_models
else:
    import archive
    import archive_models

POLICY = 'particle-thermal-1'
POPULATIONS = (1024, 4096, 16384, 65536, 131072)
GPU_POPULATIONS = (*POPULATIONS, 262144, 524288, 1048576)
CANONICAL = 4096
HOURS = (1, 3, 6)
PROBABILITIES = (.025, .10, .25, .50, .75, .90, .975)
MEASUREMENT_F = 1.25
PROCESS_F = .7
ESS_FRACTION = .5
BURN_IN_SECONDS = 1800
MIN_VISITS = 12
MAX_VISITS = 64
CUDA_TOLERANCE = 1e-8


class YieldToInference(Exception):
    """Abandon the current uncommitted visit when inference is waiting."""


def configurations(populations=POPULATIONS):
    yield {'population': CANONICAL, 'study': 'historical', 'measurement_f': MEASUREMENT_F,
           'process_f': PROCESS_F, 'ess_fraction': ESS_FRACTION}
    for population in populations:
        yield {'population': population, 'study': 'convergence', 'measurement_f': MEASUREMENT_F,
               'process_f': PROCESS_F, 'ess_fraction': ESS_FRACTION}
    yield {'population': CANONICAL, 'study': 'prior', 'measurement_f': MEASUREMENT_F,
           'process_f': PROCESS_F, 'ess_fraction': ESS_FRACTION}
    for measurement, process, threshold in ((.8, .7, .5), (1.8, .7, .5), (1.25, .35, .5),
                                              (1.25, 1.25, .5), (1.25, .7, .3), (1.25, .7, .7)):
        yield {'population': CANONICAL, 'study': 'sensitivity', 'measurement_f': measurement,
               'process_f': process, 'ess_fraction': threshold}

    if populations != POPULATIONS:
        for cap in (1.5, 3.0):
            yield {'population': 16384, 'study': 'sensitivity', 'measurement_f': MEASUREMENT_F,
                   'process_f': PROCESS_F, 'ess_fraction': ESS_FRACTION, 'heat_limit': cap}


def finite(value, lower, upper):
    return type(value) in (float, int) and lower <= value <= upper


def validate(item):
    if (type(item) is not dict or set(item) != {'scope', 'hours', 'visits', 'previous_end'}
            or item['scope'] not in ('level1', 'parked', 'stopped') or item['hours'] not in HOURS
            or not finite(item['previous_end'], 0, 5e9) or type(item['visits']) is not list
            or not MIN_VISITS <= len(item['visits']) <= MAX_VISITS):
        raise ValueError('Invalid particle manifest')
    prior = 0
    for visit in item['visits']:
        if type(visit) is not dict or set(visit) != {'observations', 'targets'}:
            raise ValueError('Invalid visit')
        obs, targets = visit['observations'], visit['targets']
        if type(obs) is not list or not 4 <= len(obs) <= 32 or type(targets) is not dict:
            raise ValueError('Invalid visit length')
        seen = prior
        for row in obs:
            if (type(row) is not list or len(row) != 5 or not finite(row[0], 1, 5e9)
                    or row[0] <= seen or row[4] != 'tessie_api'
                    or not finite(row[1], -100, 150) or not finite(row[2], -100, 150)
                    or (not finite(row[3], .15000000001, 2) if item['scope']=='level1' else row[3] != 0)):
                raise ValueError('Invalid measured observation')
            if seen!=prior and row[0]-seen>300:
                raise ValueError('Telemetry gap exceeds admissible bounds')
            seen = row[0]
        if not BURN_IN_SECONDS <= seen-obs[0][0] <= BURN_IN_SECONDS+300:
            raise ValueError('Invalid assimilation span')
        if set(targets) != {str(hour) for hour in HOURS if hour <= item['hours']}:
            raise ValueError('Invalid forecast targets')
        for hour, row in targets.items():
            if (type(row) is not list or len(row)!=3 or row[2]!='tessie_api'
                    or not finite(row[0]-seen, int(hour)*3600, int(hour)*3600+300)
                    or not finite(row[1], -100, 150)):
                raise ValueError('Invalid measured target')
        prior = targets[str(item['hours'])][0]
    train, evaluation = split(item, 'historical')
    if len(train)<4 or not evaluation:
        raise ValueError('No new evaluation days')


def split(item, study):
    visits = item['visits']
    days = sorted({int(v['observations'][-1][0]//archive.DAY) for v in visits})
    boundary = days[min(len(days)-1, max(1, 3*len(days)//4))]*archive.DAY
    if study != 'historical':
        # Identical development visits and random streams for all workload comparisons.
        development = [v for v in visits if v['targets'][str(item['hours'])][0]<boundary]
        training = development[:-6] if study=='prior' else []
        return training, development[-6:]
    cutoff = max(boundary, math.ceil(item['previous_end']/archive.DAY)*archive.DAY)
    return ([v for v in visits if v['targets'][str(item['hours'])][0]<boundary],
            [v for v in visits if v['observations'][0][0]>=cutoff])


def normalize(log_weights):
    import numpy as np
    peak = np.max(log_weights)
    scaled = np.exp(log_weights-peak)
    return scaled/scaled.sum(), float(peak+np.log(scaled.sum()))


def systematic(weights, draws, offset):
    import numpy as np
    cdf = np.cumsum(weights)
    cdf[-1] = 1
    return np.searchsorted(cdf, (np.arange(draws)+offset)/draws, side='right')


def cpu_step(states, innovation, dt, ambient, power, measured, inv_variance):
    import numpy as np
    response = -np.expm1(-states[:, 1]*dt)
    temp = states[:, 0]+(ambient-states[:, 0]+states[:, 2]*power/states[:, 1])*response+innovation
    likelihood = -.5*(temp-measured)**2*inv_variance
    return temp, likelihood


def summary(temp, weights, *, density=False):
    import numpy as np
    order = np.argsort(temp, kind='stable')
    values, mass = temp[order], weights[order]
    quantiles = np.interp(PROBABILITIES, np.cumsum(mass)-mass/2, values).tolist()
    result = {'mean': float(np.dot(temp, weights)), 'q': quantiles}
    if density:
        lo, hi = float(values[0]), float(values[-1])
        if hi-lo < .1:
            lo, hi = lo-.05, hi+.05
        bins, edges = np.histogram(values, bins=48, range=(lo,hi), weights=mass)
        result['density'] = {'lo':lo, 'hi':hi, 'mass':bins.tolist()}
    return result


def timings(step):
    return {'backend':'CUDA' if step else 'Pi CPU', 'kernel_seconds':0., 'allocated_bytes':0,
            'max_cpu_disagreement_f':0., 'max_cpu_log_likelihood_difference':0., 'steps':0}


def initialize(first,scope,cfg,rng):
    import numpy as np
    n = cfg['population']
    sigma = cfg['measurement_f']
    charging = scope=='level1'
    # Priors use the established archive effective coefficient bounds.
    initial = first[1]+sigma*rng.normal(size=n)
    fitted = cfg.get('learned_prior')
    heat_limit = cfg.get('heat_limit',5)
    if fitted:
        rates = np.exp(np.clip(rng.normal(math.log(fitted['rate']),.6,n),math.log(.015),math.log(.30)))
        heat = np.clip(rng.normal(fitted['heat'],.75,n),0,heat_limit) if charging else np.zeros(n)
    else:
        rates = np.exp(rng.uniform(math.log(.015),math.log(.30),n))
        heat = rng.uniform(0,heat_limit,n) if charging else np.zeros(n)
    states = np.column_stack((initial,rates,heat))
    log_weights = np.full(n, -math.log(n))
    ess = float(n)
    diagnostics = {'resampling':0, 'ess_min':ess, 'ess_before':ess, 'updates':0,
                   'last_observation':first[0], 'log_predictive_density':None}
    return states,log_weights,diagnostics


def assimilate(observations,scope,cfg,rng,states,log_weights,diagnostics,step,execution,*,observe=None):
    import numpy as np
    n = len(states)
    sigma = cfg['measurement_f']
    process = cfg['process_f']
    charging = scope=='level1'
    weights,_ = normalize(log_weights)
    for sequence,(prior,current) in enumerate(zip(observations,observations[1:]),1):
        dt = (current[0]-prior[0])/3600
        if not 0 < dt <= 1/12+1e-9:
            raise ValueError('Assimilation gap exceeds verified passive telemetry limit')
        observed = {'observation_at':current[0],'step':sequence,'total_steps':len(observations)-1} if observe else None
        sampled = bool(observe and sequence == len(observations)-1)
        if observe:
            observe('propagation_started',{**observed,'elapsed_hours':dt,'measured_f':current[1],
                    'ambient_f':prior[2],'power_kw':prior[3]},
                    states=states if sampled else None,weights=weights,flush=sampled)
            started = time.perf_counter()
            kernel_before = execution['kernel_seconds']
        innovation = process*math.sqrt(dt)*rng.normal(size=n)
        temp, likelihood = propagate(states, innovation, dt, prior[2], prior[3], current[1],
                                     1/sigma**2, step, execution)
        states[:,0] = temp
        if observe:
            observe('propagation_completed',{**observed,'duration_ms':(time.perf_counter()-started)*1000,
                    'kernel_ms':(execution['kernel_seconds']-kernel_before)*1000,'particles':n},
                    states=states if sampled else None,weights=weights)
            observe('likelihood_evaluated',{**observed,'model':'Gaussian','measurement_sigma_f':sigma,
                                           'max_log_likelihood':float(likelihood.max())})
        log_weights += likelihood
        weights, log_mass = normalize(log_weights)
        log_weights -= log_mass
        if observe:
            observe('weights_updated',{**observed,'max_weight':float(weights.max())},
                    states=states if sampled else None,weights=weights)
        ess = 1/float(np.dot(weights,weights))
        if observe:
            observe('ess_calculated',{**observed,'ess':ess,'threshold':cfg['ess_fraction']*n})
        diagnostics.update(ess_before=ess, ess_min=min(diagnostics['ess_min'],ess),
                           last_observation=current[0], updates=diagnostics['updates']+1,
                           log_predictive_density=log_mass-math.log(sigma*math.sqrt(2*math.pi)))
        if ess < cfg['ess_fraction']*n:
            indices = systematic(weights,n,rng.random())
            # Liu–West shrinkage plus jitter in a log rate/effective heat parameterization.
            parameters = np.column_stack((np.log(states[:,1]),states[:,2])) if charging else np.log(states[:,1,None])
            center = np.average(parameters,axis=0,weights=weights)
            centered = parameters-center
            covariance = (centered.T*weights)@centered
            root = np.linalg.cholesky(covariance+1e-12*np.eye(len(center)))
            moved = center+.98*centered[indices]+math.sqrt(1-.98**2)*(rng.normal(size=parameters.shape)@root.T)
            states = states[indices]
            states[:,1] = np.exp(np.clip(moved[:,0],math.log(.015),math.log(.30)))
            if charging:
                states[:,2] = np.clip(moved[:,1],0,cfg.get('heat_limit',5))
            weights.fill(1/n)
            log_weights.fill(-math.log(n))
            ess = float(n)
            diagnostics['resampling'] += 1
            if observe:
                observe('resampling_performed',{**observed,'particles':n,'unique_parents':int(len(np.unique(indices))),
                        'method':'Systematic + Liu–West'},states=states if sampled else None,weights=weights,indices=indices)
    return states,log_weights,weights


def summarize_posterior(states,weights,diagnostics):
    import numpy as np
    n = len(states)
    diagnostics.update(ess=1/float(np.dot(weights,weights)), max_weight=float(weights.max()), particles=n,
                       temperature=summary(states[:,0],weights), retention=summary(states[:,1],weights),
                       heat=summary(states[:,2],weights))


def forecast(observations,hours,cfg,rng,seed,states,weights,step,execution,*,visualize=False,path_count=1024,power_override=None,guard=None,observe=None,branch='continued'):
    import numpy as np
    states = states.copy()
    n = len(states)
    process = cfg['process_f']
    sigma = cfg['measurement_f']
    # Frozen issue-time ambient and charging scenario. No realized future inputs.
    issue, _, ambient, power, _ = observations[-1]
    power = power if power_override is None else power_override
    draws = systematic(weights,min(n,path_count),.5) if visualize else np.empty(0,dtype=int)
    points = systematic(weights,min(n,240),.5) if visualize else np.empty(0,dtype=int)
    unique, multiplicities = np.unique(points, return_counts=True)
    state_sample = np.round(np.column_stack((states[unique], weights[unique], multiplicities/len(points))),7).tolist() if visualize else []
    paths = [np.round(states[draws,0],2)] if visualize else []
    frame = {0:summary(states[:,0],weights,density=True)} if visualize else {}
    forecasts = {}
    observation_rng = np.random.default_rng(seed ^ 0x5A8CC817AD0345A1)
    if observe:
        observe('trajectory_started',{'branch':branch,'particles':n,'total_steps':hours*4,'ambient_f':ambient,
                                      'power_kw':power},flush=True)
        forecast_started=time.perf_counter()
    for interval in range(1,hours*4+1):
        if guard is not None:
            guard()
        innovation = process*.5*rng.normal(size=n)
        temp, _ = propagate(states, innovation,.25,ambient,power,0.,0.,step,execution)
        states[:,0] = temp
        if observe and interval in {hour*4 for hour in HOURS}:
            observe('trajectory_progress',{'branch':branch,'step':interval,'total_steps':hours*4,
                                           'elapsed_ms':(time.perf_counter()-forecast_started)*1000})
        if visualize:
            paths.append(np.round(temp[draws],2))
        observed = temp+sigma*observation_rng.normal(size=n)
        if visualize or interval in {hour*4 for hour in HOURS}:
            # Predicted observed temperatures include the same measurement model as scoring.
            aggregate = summary(observed,weights,density=visualize)
            if visualize:
                frame[interval/4] = aggregate
            if interval in {hour*4 for hour in HOURS}:
                forecasts[str(interval//4)] = {k:v for k,v in aggregate.items() if k!='density'}
                if observe:
                    density=aggregate.get('density')
                    if density is not None:
                        mass=density['mass']
                        density={**density,'mass':[sum(mass[i:i+2]) for i in range(0,len(mass),2)]}
                    observe('distribution_calculated',{'branch':branch,'horizon':interval//4,'mean_f':aggregate['mean'],
                            'quantiles_f':aggregate['q'],'density':density,'observation_noise_f':sigma})
    viz = {'issue':issue,'observations':observations,'state':state_sample,'frames':frame,
           'paths':np.array(paths).T.tolist(),'path_step_hours':.25} if visualize else None
    if observe:
        observe('trajectories_generated',{'branch':branch,'steps':hours*4,'particles':n,
                                         'duration_ms':(time.perf_counter()-forecast_started)*1000})
    return forecasts,viz


def record_execution(execution,n,started):
    execution['updates'] = execution['steps']*n
    execution['wall_seconds'] = time.perf_counter()-started
    execution['updates_per_second'] = execution['updates']/execution['wall_seconds']


def simulate(visit, scope, hours, cfg, *, step=None, visualize=False, guard=None):
    """Forecast from observations only. Targets are deliberately never read here."""
    import numpy as np
    started = time.perf_counter()
    obs = visit['observations']
    seed = int(archive.digest([POLICY, scope, obs[0][0]])[:16], 16)
    rng = np.random.default_rng(seed)
    states,log_weights,diagnostics = initialize(obs[0],scope,cfg,rng)
    execution = timings(step)
    states,log_weights,weights = assimilate(obs,scope,cfg,rng,states,log_weights,diagnostics,step,execution)
    summarize_posterior(states,weights,diagnostics)
    forecasts,viz = forecast(obs,hours,cfg,rng,seed,states,weights,step,execution,visualize=visualize,guard=guard)
    record_execution(execution,len(states),started)
    return forecasts,diagnostics,execution,viz

def propagate(states, innovation, dt, ambient, power, measure, inverse, step, execution):
    import numpy as np
    execution['steps'] += 1
    if step is None:
        return cpu_step(states,innovation,dt,ambient,power,measure,inverse)
    if not 0 < dt <= .25:
        raise ValueError('CUDA response polynomial requires a bounded time step')
    temp, likelihood, timing = step(states,innovation,dt,ambient,power,measure,inverse)
    indices = np.linspace(0,len(states)-1,48,dtype=int)
    ref_temp, ref_like = cpu_step(states[indices],innovation[indices],dt,ambient,power,measure,inverse)
    temp_error = float(np.max(np.abs(temp[indices]-ref_temp)))
    like_error = float(np.max(np.abs(likelihood[indices]-ref_like)))
    if (not np.isfinite(temp).all() or not np.isfinite(likelihood).all()
            or temp_error>CUDA_TOLERANCE or like_error>CUDA_TOLERANCE):
        raise ValueError('Particle CUDA/reference disagreement')
    execution.update(device=timing['device'], allocated_bytes=max(execution['allocated_bytes'],timing['allocated_bytes']),
                     kernel_seconds=execution['kernel_seconds']+timing['kernel_seconds'],
                     max_cpu_disagreement_f=max(execution['max_cpu_disagreement_f'],temp_error),
                     max_cpu_log_likelihood_difference=max(execution['max_cpu_log_likelihood_difference'],like_error),
                     context_reused=timing['context_reused'], buffers_reused=timing.get('buffers_reused'))
    return temp, likelihood


def baseline_row(visit,hour,training=False):
    stamp,pack,ambient,power,_ = visit['observations'][-1]
    target,actual,_ = visit['targets'][str(hour)]
    return [stamp,target if training else stamp+hour*3600,pack,ambient,power,actual]


def score(visit,item,cfg,models,*,step=None,visualize=False,guard=None):
    forecasts,diag,execution,viz = simulate(visit,item['scope'],item['hours'],cfg,step=step,visualize=visualize)
    if step and visualize:
        reference, cpu_diag, cpu_timing, _ = simulate(visit,item['scope'],item['hours'],cfg,visualize=True,guard=guard)
        disagreement = max(abs(a-b) for h in forecasts for a,b in zip(
            [forecasts[h]['mean'],*forecasts[h]['q']], [reference[h]['mean'],*reference[h]['q']]))
        if disagreement>CUDA_TOLERANCE or diag['resampling']!=cpu_diag['resampling']:
            raise ValueError('Full forecast CPU/CUDA verification failed')
        execution.update(reference_wall_seconds=cpu_timing['wall_seconds'],forecast_cpu_disagreement_f=disagreement)
    truth = visit['targets']
    if viz:
        viz['targets'] = truth
    errors = {}
    for hour, predicted in forecasts.items():
        actual = truth[hour][1]
        names = archive_models.predict(baseline_row(visit,int(hour)),models[hour]) if hour in models else {}
        errors[hour] = {name:actual-value for name,value in names.items()
                        if name in ('persistence','single_rate','median_residual','gap_ridge')}
        errors[hour]['particle'] = actual-predicted['q'][3]
    return {'issue':visit['observations'][-1][0],'forecast':forecasts,'errors':errors,
            'diagnostics':diag,'execution':execution,'visualization':viz}


def report(records):
    scores = {}
    for hour in records[0]['errors']:
        members = [r['errors'][hour] for r in records]
        scores[hour] = {name:archive.metrics([row[name] for row in members]) for name in members[0]}
        intervals = {}
        for level, lo, hi in ((50,2,4),(80,1,5),(95,0,6)):
            bounds = [(r['forecast'][hour]['q'][lo],r['forecast'][hour]['q'][hi],r['forecast'][hour]['q'][3]+r['errors'][hour]['particle']) for r in records]
            intervals[str(level)] = {'coverage':statistics.mean(a<=y<=b for a,b,y in bounds),
                                     'width_f':statistics.mean(b-a for a,b,_ in bounds)}
        scores[hour]['particle']['intervals'] = intervals
    timings = [r['execution'] for r in records]
    updates = sum(r['updates'] for r in timings)
    wall = sum(r['wall_seconds'] for r in timings)
    convergence = {h:{'mean_endpoint_f':statistics.mean(r['forecast'][h]['mean'] for r in records),
                      'mean_95_width_f':statistics.mean(r['forecast'][h]['q'][6]-r['forecast'][h]['q'][0] for r in records)}
                   for h in scores}
    endpoints={h:[[r['issue'],r['forecast'][h]['q'][3],r['forecast'][h]['q'][6]-r['forecast'][h]['q'][0]]
                  for r in records] for h in scores}
    return {'decision':'SHADOW_ONLY','scores':scores,'convergence':convergence,'endpoints':endpoints,
            'visits':len(records),'days':len({int(r['issue']//archive.DAY) for r in records}),
            'prospective':0,'execution':{**timings[0], 'wall_seconds':wall,'updates':updates,
              'updates_per_second':updates/wall,'steps':sum(r['steps'] for r in timings),
              'kernel_seconds':sum(r['kernel_seconds'] for r in timings),
              'allocated_bytes':max(r['allocated_bytes'] for r in timings),
              'max_cpu_disagreement_f':max(r['max_cpu_disagreement_f'] for r in timings),
              'max_cpu_log_likelihood_difference':max(r['max_cpu_log_likelihood_difference'] for r in timings)}}
