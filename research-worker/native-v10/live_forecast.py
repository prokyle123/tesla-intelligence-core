"""Desktop-only persistent experimental particle posterior and publication."""
import json
import math
import time

import archive
import particle

OP = 'research-live-v1'
PROTOCOL = 1
MAX_AGE = 600
DEFAULT_POPULATION = 16384
SCHEMA = """
CREATE TABLE IF NOT EXISTS live_request (
 id INTEGER PRIMARY KEY CHECK(id=1), stamp REAL NOT NULL, payload TEXT NOT NULL,
 phase TEXT NOT NULL, reason TEXT, retry_at REAL NOT NULL DEFAULT 0, touched REAL NOT NULL
);
CREATE TABLE IF NOT EXISTS live_posterior (
 id INTEGER PRIMARY KEY CHECK(id=1), stamp REAL NOT NULL, data TEXT NOT NULL, particles BLOB NOT NULL
);
CREATE TABLE IF NOT EXISTS live_trace (
 id INTEGER PRIMARY KEY AUTOINCREMENT, issue REAL NOT NULL, attempt INTEGER NOT NULL, at REAL NOT NULL,
 kind TEXT NOT NULL, data TEXT NOT NULL
);
CREATE TABLE IF NOT EXISTS live_issues (
 stamp REAL PRIMARY KEY, summary TEXT NOT NULL, visual TEXT
);
"""


class LivePreempted(Exception):
    """A live forecast batch or an inference lease needs the worker."""


def checked_input(value, now):
    if (type(value) is not dict or set(value) != {'scope', 'rows', 'sensors'}
            or value['scope'] not in ('level1', 'parked', 'stopped')
            or type(value['rows']) is not list or not 2 <= len(value['rows']) <= 36):
        raise ValueError('Invalid live measurement packet')
    scope = value['scope']
    previous = None
    for row in value['rows']:
        if (type(row) is not list or len(row) != 5 or row[4] != 'tessie_api'
                or not particle.finite(row[0], now-3600, now+15)
                or not particle.finite(row[1], -100, 150)
                or not particle.finite(row[2], -100, 150)
                or not particle.finite(row[3], .15 if scope == 'level1' else 0, 2 if scope == 'level1' else 0)
                or previous is not None and not 0 < row[0]-previous <= 300):
            raise ValueError('Invalid or discontinuous live measurement')
        previous = row[0]
    sensors = value['sensors']
    limits = {'module_min_f':(-100,150), 'module_max_f':(-100,150), 'current_a':(-3000,3000),
              'voltage_v':(0,1100), 'soc_pct':(0,100), 'reported_kw':(0,300)}
    if type(sensors) is not dict or set(sensors) != limits.keys() or any(
            v is not None and not particle.finite(v,*limits[key]) for key,v in sensors.items()):
        raise ValueError('Invalid live context')
    if not now-MAX_AGE <= previous <= now+15:
        raise ValueError('Live observation is stale')
    return previous


def exchange(db, request, now):
    fields = {'operation', 'input', 'known'}
    after = request.get('trace_after')
    if not fields <= set(request) <= fields | {'trace_after'} or (
            'trace_after' in request and (type(after) is not int or not 0 <= after < 2**63)) or (
            request['known'] is not None and not particle.finite(request['known'], 1, 5e9)):
        raise ValueError('Invalid live forecast request')
    value = request['input']
    if value is not None:
        stamp = checked_input(value, now)
        with db:
            db.execute("""INSERT INTO live_request VALUES(1,?,?,'queued',NULL,0,?)
                ON CONFLICT(id) DO UPDATE SET stamp=excluded.stamp,payload=excluded.payload,
                    phase='queued',reason=NULL,retry_at=0,touched=excluded.touched
                WHERE excluded.stamp>live_request.stamp""", (stamp,archive.encode(value),now))
    status = db.execute('SELECT stamp,phase,reason,touched FROM live_request').fetchone()
    last = db.execute('SELECT stamp,visual FROM live_issues ORDER BY stamp DESC LIMIT 1').fetchone()
    summaries = [json.loads(row[0]) for row in db.execute('SELECT summary FROM live_issues ORDER BY stamp DESC LIMIT 16')]
    out = {'operation':OP,'protocol':PROTOCOL,'status':dict(status) if status else None,'issues':summaries}
    if last and last['stamp'] != request['known']:
        out['visualization'] = json.loads(last['visual'])
    if after is not None:
        out['trace'] = read_trace(db, after)
    return out


def pending(db, now):
    return db.execute("""SELECT stamp,payload FROM live_request
        WHERE phase!='completed' AND retry_at<=? AND stamp>=?""", (now,now-MAX_AGE)).fetchone()


def phase(db, stamp, status, reason=None, retry=0):
    with db:
        db.execute('UPDATE live_request SET phase=?,reason=?,retry_at=?,touched=? WHERE stamp=?',
                   (status,reason,retry,time.time(),stamp))


def calculate(db, item, step, population=DEFAULT_POPULATION):
    trace = Trace(db,item['stamp'])
    try:
        return calculate_forecast(db,item,step,population,trace)
    except (OSError,RuntimeError,ValueError,ArithmeticError,particle.YieldToInference,LivePreempted) as error:
        trace('computation_interrupted',{'reason':type(error).__name__},flush=True)
        raise


def calculate_forecast(db, item, step, population, trace):
    """Resume the latest measured posterior. Forecast branches never mutate it."""
    import numpy as np

    if step is None:
        raise ValueError('Live forecasts require the CUDA worker')
    started = time.perf_counter()
    value = json.loads(item['payload'])
    scope, rows = value['scope'], value['rows']
    stamp, measured, ambient, power, _ = rows[-1]
    cfg = {'population':population,'measurement_f':particle.MEASUREMENT_F,
           'process_f':particle.PROCESS_F,'ess_fraction':particle.ESS_FRACTION}
    old = db.execute('SELECT * FROM live_posterior').fetchone()
    if old and old['stamp'] >= stamp:
        phase(db,stamp,'completed')
        return
    checkpoint = json.loads(old['data']) if old else None
    new_rows = [row for row in rows if not old or row[0] > old['stamp']]
    resumed = bool(checkpoint and checkpoint['scope'] == scope and checkpoint['population'] == population and
                   0 < new_rows[0][0]-old['stamp'] <= 300 and any(row[0] == old['stamp'] for row in rows))
    if resumed:
        data = np.frombuffer(old['particles'],dtype=np.float64).reshape(population,4)
        states,weights = data[:,:3].copy(),data[:,3].copy()
        rng = np.random.default_rng()
        rng.bit_generator.state = checkpoint['rng']
        diagnostics = checkpoint['diagnostics']
        observations = [checkpoint['last'],*new_rows]
        trace('posterior_loaded',{'previous_observation_at':old['stamp'],'particles':population})
    else:
        seed = int(archive.digest([OP,scope,new_rows[0][0]])[:16],16)
        rng = np.random.default_rng(seed)
        states,weights,diagnostics = particle.initialize(new_rows[0],scope,cfg,rng)
        observations = new_rows
        trace('particles_initialized',{'first_observation_at':new_rows[0][0],'particles':population})
    execution = particle.timings(step)
    states,log_weights,normalized = particle.assimilate(
        observations,scope,cfg,rng,states,weights,diagnostics,step,execution,observe=trace)
    particle.summarize_posterior(states,normalized,diagnostics)
    trace('posterior_updated',{'ess':diagnostics['ess'],'resampling_count':diagnostics['resampling'],
                              'measurement_count':len(new_rows),'weighted_pack_f':diagnostics['temperature']['mean']},
          states=states,weights=normalized,flush=True)
    checkpoint = archive.encode({'scope':scope,'population':population,'last':rows[-1],
                                  'rng':rng.bit_generator.state,'diagnostics':diagnostics})
    seed = int(archive.digest([OP,scope,stamp])[:16],16)
    # Common forecast random numbers reduce sampling noise in the contrast.
    hours = 6
    forecast,visual = particle.forecast(rows,hours,cfg,np.random.default_rng(seed),seed,states,normalized,
                                       step,execution,visualize=True,path_count=1200,observe=trace)
    scenarios = {}
    if scope == 'level1':
        scenarios['charge_interruption'],_ = particle.forecast(
            rows,hours,cfg,np.random.default_rng(seed),seed,states,normalized,step,execution,power_override=0,
            observe=trace,branch='charge_interruption')
        trace('scenario_generated',{'branch':'charge_interruption','power_kw':0,'ambient_f':ambient})
    particle.record_execution(execution,population,started)
    published = time.time()
    summary = {'issue':stamp,'published_at':published,'scope':scope,'measured_f':measured,'ambient_f':ambient,
               'power_kw':power,'sensors':value['sensors'],'population':population,'new_observations':len(new_rows),
               'assimilation_updates':len(observations)-1,'initialization':not resumed,'configuration':cfg,
               'diagnostics':diagnostics,'forecast':forecast,'scenarios':scenarios,'execution':execution,
               'physical':{str(h):measured+(ambient-measured)*(1-math.exp(-.0659*h)) for h in particle.HOURS}}
    with db:
        db.execute('INSERT OR REPLACE INTO live_posterior VALUES(1,?,?,?)',
                   (stamp,checkpoint,np.column_stack((states,log_weights)).tobytes()))
        db.execute('UPDATE live_issues SET visual=NULL WHERE visual IS NOT NULL')
        db.execute('INSERT INTO live_issues VALUES(?,?,?)',(stamp,archive.encode(summary),archive.encode(visual)))
        db.execute('DELETE FROM live_issues WHERE stamp NOT IN (SELECT stamp FROM live_issues ORDER BY stamp DESC LIMIT 160)')
        db.execute("UPDATE live_request SET phase='completed',reason=NULL,touched=? WHERE stamp=?",(published,stamp))
    trace('prediction_published',{'publication_at':published,'particles':population,'paths':len(visual['paths']),
                                   'kernel_ms':execution['kernel_seconds']*1000,'backend':execution['backend']},flush=True)
    with db:
        db.execute('DELETE FROM live_trace WHERE id <= (SELECT max(id)-12000 FROM live_trace)')
    return summary


class Trace:
    """Bounded observations emitted at actual numerical and publication boundaries."""

    def __init__(self, db, issue):
        self.db = db
        self.issue = issue
        self.attempt = time.time_ns()
        self.buffer = []

    def __call__(self, kind, details=None, *, states=None, weights=None, indices=None, flush=False):
        if states is not None:
            import numpy as np

            positions = np.linspace(0, len(states)-1, min(len(states), 80), dtype=int)
            ancestry = indices[positions] if indices is not None else positions
            sample = np.column_stack((positions, states[positions], weights[positions], ancestry))
            details = {**(details or {}), 'sample': np.round(sample, 10).tolist()}
        self.buffer.append((self.issue, self.attempt, time.time(), kind, archive.encode(details or {})))
        if flush or len(self.buffer) >= 48:
            self.persist()

    def persist(self):
        if not self.buffer:
            return
        with self.db:
            self.db.executemany('INSERT INTO live_trace(issue,attempt,at,kind,data) VALUES(?,?,?,?,?)', self.buffer)
        self.buffer.clear()


def read_trace(db, after):
    rows = db.execute('SELECT * FROM live_trace WHERE id>? ORDER BY id LIMIT 96',(after,)).fetchall()
    return [{**dict(row), 'data':json.loads(row['data'])} for row in rows]
