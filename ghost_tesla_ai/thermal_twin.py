"""Research-only reduced-order thermal state for the vehicle's observed recovery regimes."""
from contextlib import closing
from collections import defaultdict
from bisect import bisect_left
from dataclasses import dataclass
from itertools import groupby, product
import hashlib
import json
import math
from pathlib import Path
import sqlite3
from tempfile import NamedTemporaryFile
import time
import zlib

import numpy as np

from . import config, thermal_outcomes, thermal_recovery as recovery, thermal_trajectory as thermal

POLICY = 'thermal-twin-rc-v4'
HORIZONS = (5, 15, 30, 60, 120, 180, 240, 360, 720)
ARCHIVE = recovery.ROOT / 'archive.sqlite3'
SIGNAL_STATUS = 'thermal-signal-availability.json'
SCHEMA = """
CREATE TABLE IF NOT EXISTS thermal_twin_experiments(
 generation TEXT PRIMARY KEY, vehicle TEXT NOT NULL, regime TEXT NOT NULL,
 newest REAL NOT NULL, recorded_at REAL NOT NULL, report TEXT NOT NULL);
CREATE INDEX IF NOT EXISTS thermal_twin_latest
 ON thermal_twin_experiments(vehicle,regime,newest DESC,recorded_at DESC);
CREATE TABLE IF NOT EXISTS thermal_twin_cohorts(
 generation TEXT PRIMARY KEY, encoding TEXT NOT NULL, archived BLOB NOT NULL);
CREATE TABLE IF NOT EXISTS thermal_twin_sources(
 sha256 TEXT PRIMARY KEY, source BLOB NOT NULL);
CREATE TABLE IF NOT EXISTS thermal_twin_state(
 vehicle TEXT PRIMARY KEY, generation TEXT NOT NULL, observed_at REAL NOT NULL,
 regime TEXT NOT NULL, state TEXT NOT NULL);
CREATE TABLE IF NOT EXISTS thermal_twin_outcomes(
 vehicle TEXT NOT NULL, generation TEXT NOT NULL, parked INTEGER NOT NULL, regime TEXT NOT NULL,
 horizon INTEGER NOT NULL, measured_at REAL NOT NULL, issued_at REAL NOT NULL, forecast_f REAL NOT NULL,
 persistence_f REAL NOT NULL, target_at REAL NOT NULL, actual_at REAL, actual_f REAL, disposition TEXT,
 PRIMARY KEY(vehicle,generation,parked,regime,horizon));
CREATE INDEX IF NOT EXISTS thermal_twin_pending ON thermal_twin_outcomes(target_at) WHERE disposition IS NULL;
CREATE TABLE IF NOT EXISTS thermal_twin_candidate_issues(
 vehicle TEXT NOT NULL, generation TEXT NOT NULL, parked INTEGER NOT NULL, regime TEXT NOT NULL,
 horizon INTEGER NOT NULL, family TEXT NOT NULL, model_generation TEXT NOT NULL,
 point_f REAL NOT NULL, lower_f REAL, upper_f REAL,
 PRIMARY KEY(vehicle,generation,parked,regime,horizon,family)
);
CREATE TABLE IF NOT EXISTS thermal_twin_issue_context(
 vehicle TEXT NOT NULL, generation TEXT NOT NULL, parked INTEGER NOT NULL, regime TEXT NOT NULL,
 horizon INTEGER NOT NULL, ambient_band TEXT NOT NULL,
 PRIMARY KEY(vehicle,generation,parked,regime,horizon)
);
"""


def canonical(value):
    return json.dumps(value, sort_keys=True, separators=(',', ':'), allow_nan=False)


@dataclass
class Network:
    """Thermal network in Fahrenheit and hours. Capacities are relative to the observed node."""
    capacity: tuple
    coupling: tuple
    loss: float
    gain: float
    offset: float

    def __post_init__(self):
        if (len(self.capacity) not in (1, 2, 3) or len(self.capacity) != len(self.coupling)+1
                or not all(math.isfinite(x) and x > 0 for x in (*self.capacity, *self.coupling, self.loss))
                or not 0 <= self.gain <= 4 or not -20 <= self.offset <= 20):
            raise ValueError('Unphysical thermal network')
        laplacian = np.zeros((len(self.capacity), len(self.capacity)))
        for i, link in enumerate(self.coupling):
            laplacian[i:i+2, i:i+2] += link * np.array([[1, -1], [-1, 1]])
        laplacian[-1, -1] += self.loss
        self.scale = np.sqrt(self.capacity)
        self.rates, self.modes = np.linalg.eigh(-laplacian / np.outer(self.scale, self.scale))
        self.heat = np.zeros(len(self.capacity))
        self.heat[0] = self.gain / self.capacity[0]

    def transition(self, hours):
        elapsed = np.asarray(hours)[..., None]
        decay = np.exp(elapsed * self.rates)
        integral = np.expm1(elapsed * self.rates) / self.rates
        transform = self.modes / self.scale[:, None]
        inverse = self.modes.T * self.scale
        return ((transform * decay[..., None, :]) @ inverse,
                ((transform * integral[..., None, :]) @ inverse) @ self.heat)

    def initial(self, measured, ambient, age):
        state = np.full(len(self.capacity), measured, dtype=float)
        state[1:] += self.offset * math.exp(-age)
        if len(state) == 3:
            state[2] = .75 * state[2] + .25 * ambient
        return state, np.diag([.45**2] + [9.] * (len(state)-1))

    def propagate(self, state, hours, ambient, power):
        matrix, heat = self.transition(hours)
        ambient, power = np.asarray(ambient)[..., None], np.asarray(power)[..., None]
        return ambient + (matrix @ (state-ambient)[..., None])[..., 0] + heat*power

    def assimilate(self, state, covariance, hours, ambient, power, measured):
        matrix, _ = self.transition(hours)
        state = self.propagate(state, hours, ambient, power)
        covariance = matrix @ covariance @ matrix.T + np.eye(len(state))*(.025+.7*hours)
        if measured is not None:
            innovation = float(measured-state[0])
            noise = .45**2 + max(abs(innovation)-1.5, 0.)**2
            gain = covariance[:, 0]/(covariance[0, 0]+noise)
            state += gain*np.clip(innovation, -6., 6.)
            update = np.eye(len(state))
            update[:, 0] -= gain
            covariance = update @ covariance @ update.T + noise*np.outer(gain, gain)
        return np.clip(state, -80., 170.), covariance

    def issue(self, case, adaptive=True):
        _, age, pack, ambient, power, _, trace = case
        if not adaptive or len(trace) < 2:
            return self.initial(pack, ambient, age)
        hours = (trace[1][0]-trace[0][0])/3600.
        state, covariance = self.initial(trace[0][1], ambient, max(0., age-hours))
        return self.assimilate(state, covariance, hours, ambient, power, pack)


def candidates(regime):
    gains = (0., .25, .75) if regime in ('passive_level1','sustained_level1') else (0.,)
    for loss, gain in product((.025, .07, .15, .3), gains):
        yield 'rc1', ((1.,), (), loss, gain, 0.)
        for ratio, coupling, offset in product((.25, .75, 1.5), (.15, .5, 1.2), (-7., -3., 0., 3., 7.)):
            yield 'rc2', ((1., ratio), (coupling,), loss, gain, offset)
            for casing in (.3, .9):
                yield 'rc3', ((1., ratio, casing), (coupling, .45), loss, gain, offset)


def partition(visits):
    days = sorted({int(row[0]//recovery.DAY) for row in visits})
    if len(days) < 12:
        return None
    boundaries = [days[int(fraction*len(days))]*recovery.DAY for fraction in (.55, .76)]
    groups = [[], [], []]
    for case in visits:
        stamp = case[0]
        index = sum(stamp >= boundary for boundary in boundaries)
        end = (*boundaries, math.inf)[index]
        targets = [item for item in case[5] if item[1] < end
                   and 0 <= item[1]-stamp-item[0]*3600 <= min(300., item[0]*1200)]
        if targets:
            groups[index].append([*case[:5], targets, case[6]])
    return groups


def sustained_level1(source, vehicle, manifest):
    """Reverify the enrolled development visits against the original Tessie rows."""
    if not manifest.is_file() or manifest.stat().st_size > 2_000_000:
        return []
    catalog = json.loads(manifest.read_text(encoding='utf-8-sig'))
    if catalog.get('policy') != 'eki-trajectory-development-v1':
        return []
    visits, last = [], 0.
    columns = ','.join((*thermal.FIELDS,'raw_json'))
    for visit in sorted(catalog['visits'],key=lambda item:item['issue']):
        issue, points = visit['issue'], visit['rows']
        if not 30 <= len(points) <= 450 or points[0][0] <= last:
            continue
        times = [point[0] for point in points]
        index = bisect_left(times,issue)
        if not 1 <= index < len(points) or times[index]!=issue:
            continue
        rows = source.execute(f"""SELECT {columns} FROM telemetry WHERE car_id=? AND source='tessie_api'
            AND ts BETWEEN ? AND ? ORDER BY ts,id LIMIT 451""",(vehicle,times[0],times[-1])).fetchall()
        if len(rows) != len(points):
            continue
        verified = True
        previous = times[0]-1
        for row,(stamp,pack_f,ambient_f,power_kw) in zip(rows,points,strict=True):
            if (not 0<stamp-previous<=thermal.MAX_GAP or row['ts']!=stamp
                    or not thermal.timestamp_verified(row) or thermal.classify(row)!='passive_level1'
                    or thermal.fahrenheit(thermal.number(row['battery_temp_c'])) != pack_f
                    or thermal.fahrenheit(thermal.number(row['outside_temp_c'])) != ambient_f
                    or thermal.number(row['charge_input_kw'])!=power_kw):
                verified = False
                break
            previous = stamp
        if not verified:
            continue
        targets = []
        for minutes in HORIZONS:
            target = issue+minutes*60
            end = bisect_left(times,target)
            if end<len(times) and times[end]-target<=min(300.,minutes*20):
                targets.append([minutes/60,times[end],points[end][1]])
        if targets:
            _, pack_f, ambient_f, power_kw = points[index]
            visits.append([issue,(issue-times[0])/3600,pack_f,ambient_f,power_kw,targets,
                           [points[index-1][:2],points[index][:2]]])
            last = times[-1]
    return visits


def design(cases):
    indices, horizons, outcomes, elapsed = [], [], [], []
    for index, case in enumerate(cases):
        for hour, _, observed in case[5]:
            indices.append(index)
            horizons.append(round(hour*60))
            outcomes.append(observed)
            elapsed.append(hour)
    return (np.asarray(indices, dtype=int), np.asarray(horizons, dtype=int),
            np.asarray(outcomes), np.asarray(elapsed))


def predict(network, cases, rows, adaptive):
    indices, _, _, elapsed = rows
    initial = np.asarray([network.issue(case, adaptive)[0] for case in cases])[indices]
    ambient, power = np.asarray([case[3:5] for case in cases]).T[:, indices]
    return network.propagate(initial, elapsed, ambient, power)[:, 0]


def balanced_mae(expected, predicted, horizons):
    return float(np.mean([np.mean(np.abs(expected[horizons==h]-predicted[horizons==h]))
                          for h in np.unique(horizons)]))


def metrics(error):
    return {'mae_f': float(np.abs(error).mean()), 'rmse_f': float(np.sqrt(np.mean(error**2))),
            'bias_f': float(error.mean()), 'worst_f': float(np.abs(error).max())}


def ensemble_weights(inputs, target, days):
    """Prefer simpler convex combinations and measure sensitivity to whole days."""
    width = inputs.shape[1]
    candidates = [*np.eye(width), *(np.asarray(w)/4 for w in product(range(5), repeat=width) if sum(w)==4)]

    def select(x, y):
        return min(candidates, key=lambda w: np.mean(np.abs(x @ w-y)) + .05*(np.count_nonzero(w)-1))

    weights = select(inputs, target)
    omitted = np.asarray([select(inputs[days!=day],target[days!=day])
                          for day in np.unique(days) if np.any(days!=day)])
    ranges = np.stack((omitted.min(axis=0),omitted.max(axis=0)),axis=1) if len(omitted) else None
    return weights, ranges


def features(cases, rows, physics):
    inputs = []
    for i, h, seed in zip(rows[0], rows[1], physics, strict=True):
        _, age, pack, air, power, _, trace = cases[i]
        inputs.append(issue_features(age,pack,air,power,trace,h,seed))
    return np.asarray(inputs)


def issue_features(age,pack,air,power,trace,horizon,physics):
    slope = trace[-1][1]-trace[0][1]
    return [(pack-55)/25,(air-45)/25,(pack-air)/30,power/2,age,
            slope/3,math.log1p(horizon)/5,(physics-pack)/8]


def worker_rows(cases, rows, physics, horizon):
    """Existing EDGE residual wire layout. The final holdout stays on the Pi."""
    records = []
    for i, h, actual, seed in zip(rows[0], rows[1], rows[2], physics, strict=True):
        if h != horizon:
            continue
        stamp, age, pack, air, power, _, trace = cases[i]
        x = [1., (pack-55)/25, (air-45)/25, (pack-air)/25, power,
             (trace[-1][1]-trace[0][1])/3, (seed-pack)/5]
        records.append([x, float(seed), float(actual), int(stamp//recovery.DAY), pack])
    return records


def neural(inputs, outputs, direct):
    from sklearn.neural_network import MLPRegressor
    cases, rows, seed = inputs
    x = features(cases, rows, seed)
    regressor = MLPRegressor(hidden_layer_sizes=(4,), solver='lbfgs', alpha=2.,
                            random_state=65, max_iter=400)
    regressor.fit(x, rows[2]-(55. if direct else seed))
    low, high = x.min(axis=0), x.max(axis=0)
    results = []
    for cases, rows, seed in outputs:
        x = features(cases, rows, seed)
        supported = ((x >= low-.05) & (x <= high+.05)).all(axis=1)
        estimate = regressor.predict(x)
        adjusted = 55.+estimate if direct else seed+np.clip(estimate, -3., 3.)
        results.append(np.where(supported, adjusted, seed))
    return results, {'weights': [w.tolist() for w in regressor.coefs_],
                     'bias': [b.tolist() for b in regressor.intercepts_],
                     'activation': 'relu', 'input_bounds': [low.tolist(), high.tolist()]}


def mobile_replay(training, development):
    """Fit the deployed phone's fixed-width FP32 inference contract."""
    from sklearn.neural_network import MLPRegressor

    def inputs(records):
        return [[row[0][3]*25/40, row[0][4]/2, (row[4]-50)/40] for row in records]

    x = inputs(training)
    residual = [actual-seed for _, seed, actual, _, _ in training]
    net = MLPRegressor(hidden_layer_sizes=(6,), solver='lbfgs', alpha=2.,
                       random_state=65, max_iter=400).fit(x, residual)
    hidden = np.column_stack((net.coefs_[0].T, net.intercepts_[0])).ravel()
    weights = np.concatenate((hidden, net.coefs_[1].ravel(), net.intercepts_[1]))
    development_x = np.asarray(inputs(development))
    correction = net.predict(development_x)
    if np.max(np.abs(correction)) > 3.:
        return None
    return {'weights': weights.tolist(),
            'rows': [[*x, record[1]] for x, record in zip(development_x.tolist(), development, strict=True)],
            'observed': [record[2] for record in development],
            'days': [record[3] for record in development]}


def study(regime, visits):
    report = {'policy': POLICY, 'status': 'insufficient_evidence', 'regime': regime,
              'visits': len(visits), 'evidence': 'retrospective_replay', 'production_eligible': False,
              'observation': 'Tessie normalized pack channel, including module-extreme midpoint proxy'}
    groups = partition(visits)
    if not groups or any(len({int(v[0]//recovery.DAY) for v in group}) < minimum
                         for group, minimum in zip(groups, (6, 3, 3), strict=True)):
        return report
    training, development, holdout = groups
    train, dev, test = [design(group) for group in groups]
    # Fit the recovery form on the same training data, without reserving an inner holdout.
    rates = (.015, .035, .06, .10, .16, .25)
    gains = (0., .2, .45, .75) if regime in ('passive_level1','sustained_level1') else (0.,)
    recovery_grid = product(rates, gains, (-4., -2., -1., 0., 1., 2., 4.), (.25, .5, 1., 1.5))

    def recovery_predict(params, cases, rows):
        return np.asarray([cases[i][2]+recovery.change(params, hour, *cases[i][1:5])
                           for i, hour in zip(rows[0], rows[3], strict=True)])

    reference = min(recovery_grid, key=lambda p: balanced_mae(
        train[2], recovery_predict(p, training, train), train[1]))
    dev_predictions = {'persistence': np.asarray([development[i][2] for i in dev[0]]),
                       'recovery_form': recovery_predict(reference, development, dev)}
    test_predictions = {'persistence': np.asarray([holdout[i][2] for i in test[0]]),
                        'recovery_form': recovery_predict(reference, holdout, test)}
    fits, trials = {}, []
    for family, params in candidates(regime):
        network = Network(*params)
        for adaptive in (False, True):
            name = family + ('_filter' if adaptive else '')
            score = balanced_mae(train[2], predict(network, training, train, adaptive), train[1])
            trials.append((name,params,score))
            if name not in fits or score < fits[name][0]:
                fits[name] = (score, params, adaptive)
    for name, (_, params, adaptive) in fits.items():
        network = Network(*params)
        dev_predictions[name] = predict(network, development, dev, adaptive)
        test_predictions[name] = predict(network, holdout, test, adaptive)
    physical = min(fits, key=lambda name: balanced_mae(dev[2], dev_predictions[name], dev[1])+.02*(int(name[2])-1))
    model = Network(*fits[physical][1])
    # Relative thermal coefficients are fitted. Distinct parameter values can yield similar outputs.
    hours = np.array([.0833, .25, .5, 1., 3., 6.])
    matrix, _ = model.transition(hours)
    singular = np.linalg.svd(matrix[:, 0, :], compute_uv=False)
    artifacts = {}
    train_seed = predict(model, training, train, fits[physical][2])
    if len(training) >= 12 and len(train[0]) >= 24:
        for name, direct in (('neural_residual', False), ('neural_direct', True)):
            (dev_predictions[name], test_predictions[name]), artifacts[name] = neural(
                (training, train, train_seed),
                ((development, dev, dev_predictions[physical]), (holdout, test, test_predictions[physical])), direct)
    near_best = [params for name,params,mae in trials if name==physical and mae <= fits[physical][0]+.05]
    nearby_loss = [params[2] for params in near_best]
    horizons, worker_studies = {}, {}
    for horizon in HORIZONS:
        on_dev = dev[1] == horizon
        on_test = test[1] == horizon
        train_count = int(np.count_nonzero(train[1] == horizon))
        result = {'training': train_count, 'development': int(on_dev.sum()), 'holdout': int(on_test.sum())}
        if regime == 'parked_unplugged' and train_count >= 8 and on_dev.sum() >= 4 and horizon in (5, 15, 30):
            worker_studies[str(horizon)] = [
                worker_rows(training, train, train_seed, horizon),
                worker_rows(development, dev, dev_predictions[physical], horizon),
            ]
        if on_test.any():
            result['metrics'] = {name: metrics(pred[on_test]-test[2][on_test])
                                 for name, pred in test_predictions.items()}
        horizons[str(horizon)] = result
        if min(train_count, on_dev.sum(), on_test.sum()) < 3:
            continue
        members = ('recovery_form', physical) + (('neural_residual',) if artifacts else ())
        x = np.column_stack([dev_predictions[name][on_dev] for name in members])
        target = dev[2][on_dev]
        best_single = min(range(len(members)), key=lambda i: np.mean(np.abs(x[:, i]-target)))
        days = np.asarray([int(development[i][0]//recovery.DAY) for i in dev[0][on_dev]])
        weight, ranges = ensemble_weights(x,target,days)
        verification = np.column_stack([test_predictions[name][on_test] for name in members]) @ weight
        error = verification-test[2][on_test]
        calibration = np.abs(x @ weight-target)
        radius = float(np.quantile(calibration, .9, method='higher'))
        bands = {}
        for label, lower, upper in (('below_32_f', -math.inf, 32), ('32_to_50_f', 32, 50),
                                    ('50_f_or_above', 50, math.inf)):
            band = np.asarray([lower <= holdout[i][3] < upper for i in test[0][on_test]])
            if band.any():
                bands[label] = {'visits': int(band.sum()), **metrics(error[band])}
        result.update(ensemble=metrics(error), ensemble_members=dict(zip(members, weight.tolist(), strict=True)),
                      development_weight_range=dict(zip(members,ranges.tolist(),strict=True)) if ranges is not None else None,
                      development_best_member=members[best_single], error_radius_f=radius,
                      observed_holdout_coverage=float(np.mean(np.abs(error) <= radius)), ambient_bands=bands,
                      interval_kind='development empirical error scenario')
    mobile = mobile_replay(*worker_studies['15']) if '15' in worker_studies else None
    report.update(status='shadow', partition_visits=[len(group) for group in groups],
                  evidence='enrolled_level1_development_replay' if regime=='sustained_level1' else report['evidence'],
                  searches=len(trials), physical_model=physical,
                  physical_parameters=fits[physical][1], adaptive=fits[physical][2],
                  observability_singular_values=singular.tolist(), models=fits,
                  neural_models=artifacts, matched_recovery_parameters=reference,
                  parameter_profile={'near_best_training_fits':len(near_best),
                                     'loss_span_per_hour':[min(nearby_loss),max(nearby_loss)],
                                     'training_mae_tolerance_f':.05},
                  horizons=horizons, worker_studies=worker_studies, mobile_replay=mobile)
    return report


def latest(archive, vehicle, regime):
    return archive.execute("""SELECT generation, newest, report FROM thermal_twin_experiments
        WHERE vehicle=? AND regime=? ORDER BY newest DESC,recorded_at DESC LIMIT 1""",
        (str(vehicle), regime)).fetchone()


def refresh_signal_status(directory):
    from . import telemetry_registry as registry
    vehicle = registry.latest_vehicle()
    if not vehicle or not registry.STORE.is_file():
        return
    fields = ('module_min_c','module_max_c','ambient_c','pack_voltage_v','pack_current_a',
              'charger_power_kw','cabin_overheat_cooling','preconditioning_enabled')
    inventory = registry.signal_inventory(vehicle)
    status = {'sampled_at':time.time(),'signals':{key:inventory[key] for key in fields}}
    with NamedTemporaryFile(mode='w',dir=directory,prefix='.thermal-signals-',delete=False) as stream:
        path=Path(stream.name)
        try:
            stream.write(canonical(status))
            stream.flush()
            path.replace(directory/SIGNAL_STATUS)
        finally:
            path.unlink(missing_ok=True)


def refresh(archive_path, vehicle, cohorts, now):
    summaries = {}
    source = Path(__file__).read_bytes()
    revision = hashlib.sha256(source).hexdigest()
    for regime, visits in cohorts.items():
        if not visits:
            continue
        newest = visits[-1][0]
        content = canonical([POLICY, regime, visits]).encode()
        generation = hashlib.sha256(content).hexdigest()
        with closing(sqlite3.connect(archive_path, timeout=3)) as archive:
            archive.executescript(SCHEMA)
            prior = latest(archive, vehicle, regime)
        if prior and json.loads(prior[2])['policy']==POLICY and (generation == prior[0] or newest <= prior[1] or
                      len({v[0]//recovery.DAY for v in visits if v[0]>prior[1]}) < 3):
            if generation == prior[0]:
                with closing(sqlite3.connect(archive_path, timeout=3)) as archive, archive:
                    archive.execute('INSERT OR IGNORE INTO thermal_twin_cohorts VALUES(?,?,?)',
                                    (generation,'zlib-json',zlib.compress(content)))
            continue
        started = time.monotonic()
        report = study(regime, visits)
        report.update(generation=generation, dataset_sha256=generation, runtime_seconds=time.monotonic()-started,
                      source_sha256=revision, trained_at=now)
        with closing(sqlite3.connect(archive_path, timeout=3)) as archive, archive:
            archive.execute('INSERT OR IGNORE INTO thermal_twin_sources VALUES(?,?)',(revision,source))
            archive.execute('INSERT OR IGNORE INTO thermal_twin_cohorts VALUES(?,?,?)',
                            (generation,'zlib-json',zlib.compress(content)))
            archive.execute('INSERT OR IGNORE INTO thermal_twin_experiments VALUES(?,?,?,?,?,?)',
                            (generation, str(vehicle), regime, newest, now, canonical(report)))
        summaries[regime] = report['status']
    return summaries


def prospective_review(archive, now):
    """Score review evidence using the incumbent and persistence on the same visits."""
    rows = archive.execute("""SELECT o.vehicle,o.generation,o.parked,o.regime,o.horizon,
        o.rowid,o.issued_at,o.target_at,o.actual_f,o.forecast_f,o.persistence_f,
        b.ambient_band,r.model_generation,r.point_f,c.family,c.model_generation,c.point_f
        FROM thermal_twin_outcomes o
        LEFT JOIN thermal_twin_issue_context b USING(vehicle,generation,parked,regime,horizon)
        LEFT JOIN thermal_twin_candidate_issues r
          ON (r.vehicle,r.generation,r.parked,r.regime,r.horizon)=
             (o.vehicle,o.generation,o.parked,o.regime,o.horizon) AND r.family='authoritative_reference'
        LEFT JOIN thermal_twin_candidate_issues c
          ON (c.vehicle,c.generation,c.parked,c.regime,c.horizon)=
             (o.vehicle,o.generation,o.parked,o.regime,o.horizon) AND c.family IN ('ensemble','neural_residual')
        WHERE o.disposition='resolved' AND o.measured_at<=o.issued_at
        AND o.issued_at<o.target_at AND o.actual_at>=o.target_at AND o.actual_at<=?
        AND o.issued_at>=?
        """, (now,now-90*thermal_outcomes.DAY)).fetchall()
    groups = defaultdict(dict)
    for vehicle,g,session,regime,h,rowid,issued,target,actual,rc,persistence,band,ref,served,family,model,point in rows:
        alternatives = [('thermal_twin',g,rc)]
        if family:
            alternatives.append((family,model,point))
        for name,revision,value in alternatives:
            key=(vehicle,g,regime,h,band,ref,name,revision)
            item={'id':rowid,'issued_at':issued,'window_end':target,'session':session,
                  'candidate_error':value-actual,'persistence_error':persistence-actual,
                  'served_error':None if served is None else served-actual}
            groups[key][rowid]=item
    result=[]
    required=thermal_outcomes.LEVEL1_REQUIRED_WINDOWS
    required_days=thermal_outcomes.LEVEL1_REQUIRED_DAYS
    for (_,generation,regime,horizon,band,reference,family,revision),group in groups.items():
        matched=list(thermal_outcomes.independent(group.values()))
        days=len({int(row['issued_at']//thermal_outcomes.DAY) for row in matched})
        ready=bool(reference and band not in (None,'unknown') and len(matched)>=required and days>=required_days)
        score={'generation':generation,'regime':regime,'horizon_minutes':horizon,'ambient_band':band or 'unknown',
               'reference_generation':reference,'family':family,'model_generation':revision,
               'sessions':len(matched),'days':days,'required_sessions':required,'required_days':required_days,
               'status':'collecting','approval_required':True}
        if ready:
            halves=(matched[:len(matched)//2],matched[len(matched)//2:])
            def mae(block,key):
                return math.fsum(abs(row[key]) for row in block)/len(block)
            score['chronological_mae']=[{key:mae(block,key+'_error') for key in ('candidate','persistence','served')}
                                       for block in halves]
            score['signed_bias_f']=math.fsum(row['candidate_error'] for row in matched)/len(matched)
            gain=thermal_outcomes.LEVEL1_MIN_IMPROVEMENT
            passes=abs(score['signed_bias_f'])<=thermal_outcomes.LEVEL1_MAX_BIAS_F and all(
                item['candidate']<(1-gain)*min(item['persistence'],item['served']) for item in score['chronological_mae'])
            score['status']='review_ready' if passes else 'below_accuracy_gate'
        result.append(score)
    return result


def read_status(archive_path=ARCHIVE, now=None):
    now = time.time() if now is None else now
    try:
        with closing(sqlite3.connect(archive_path.resolve().as_uri()+'?mode=ro',
                                     uri=True,timeout=.15)) as archive:
            reports = archive.execute("""SELECT report FROM thermal_twin_experiments a
                WHERE generation=(SELECT generation FROM thermal_twin_experiments b
                WHERE b.vehicle=a.vehicle AND b.regime=a.regime
                ORDER BY newest DESC,recorded_at DESC LIMIT 1)
                ORDER BY newest DESC LIMIT 12""").fetchall()
            current = archive.execute("""SELECT observed_at,state FROM thermal_twin_state
                ORDER BY observed_at DESC LIMIT 1""").fetchone()
            outcomes = archive.execute("""SELECT generation,regime,horizon,count(*),
                avg(abs(forecast_f-actual_f)),avg(abs(persistence_f-actual_f))
                FROM thermal_twin_outcomes WHERE disposition='resolved'
                GROUP BY generation,regime,horizon ORDER BY max(issued_at) DESC LIMIT 50""").fetchall()
            matched = archive.execute("""SELECT c.generation,c.regime,c.horizon,c.family,c.model_generation,count(*),
                avg(abs(c.point_f-o.actual_f)),avg(abs(o.forecast_f-o.actual_f)),
                avg(CASE WHEN c.lower_f IS NOT NULL THEN o.actual_f BETWEEN c.lower_f AND c.upper_f END)
                FROM thermal_twin_candidate_issues c JOIN thermal_twin_outcomes o
                USING(vehicle,generation,parked,regime,horizon) WHERE o.disposition='resolved'
                GROUP BY c.generation,c.regime,c.horizon,c.family,c.model_generation
                ORDER BY max(o.issued_at) DESC LIMIT 100""").fetchall()
            review = prospective_review(archive,now)
    except (sqlite3.OperationalError, OSError):
        return {'status': 'unavailable', 'experiments': [], 'state': None}
    experiments = [json.loads(raw) for raw, in reports]
    for experiment in experiments:
        experiment.pop('models', None)
        experiment.pop('worker_studies', None)
        experiment.pop('mobile_replay', None)
        experiment['neural_models'] = sorted(experiment.get('neural_models', {}))
    state = json.loads(current[1]) if current and 0 <= now-current[0] <= thermal.MAX_GAP else None
    try:
        signals = json.loads(archive_path.with_name(SIGNAL_STATUS).read_text())
    except (OSError,ValueError):
        signals = None
    return {'status': 'shadow' if any(r['status']=='shadow' for r in experiments) else 'insufficient_evidence',
            'experiments': experiments,
            'signal_availability': signals,
            'prospective': [
                dict(generation=g, regime=r, horizon_minutes=h, visits=n, twin_mae_f=m, persistence_mae_f=p)
                for g,r,h,n,m,p in outcomes],
            'matched_prospective': [
                dict(generation=g,regime=r,horizon_minutes=h,family=f,model_generation=model,
                     visits=n,mae_f=value,twin_matched_mae_f=twin,observed_coverage=coverage)
                for g,r,h,f,model,n,value,twin,coverage in matched],
            'prospective_review': review,
            'state': state if state and state['status']=='shadow' else None}


def scenarios(network, state, covariance, ambient, power, regime, samples=1024):
    """Conditional sensitivity study using declared perturbations and unchanged environment."""
    rng = np.random.default_rng(805)
    starts = rng.multivariate_normal(state, covariance, size=samples)
    air = np.clip(rng.normal(ambient, 3., samples), -80., 135.)
    charging = regime in ('passive_level1','sustained_level1')
    watts = np.clip(rng.normal(power, .1, samples), .15, 2.) if charging else np.zeros(samples)
    # First passage is sampled on a five-minute grid under this scenario, independent of qualification.
    elapsed = np.arange(5, 361, 5)/60.
    paths = network.propagate(starts[:, None, :], elapsed[None, :], air[:, None], watts[:, None])[:, :, 0]
    paths = np.column_stack((starts[:,0],paths))
    below = paths <= 32.
    hits = below.any(axis=1)
    crossings = np.argmax(below[hits],axis=1)*5
    contribution = {}
    if charging:
        stopped = network.propagate(starts[:, None, :], elapsed[None, :], air[:, None], np.zeros((samples,1)))[:, :, 0]
        for index in (11,35,71):
            contribution[str(int(round(elapsed[index]*60)))] = np.quantile(
                paths[:,index+1]-stopped[:,index],[.05,.5,.95]).tolist()
    return {'kind': 'uncalibrated_conditional_scenario', 'samples': samples, 'threshold_f': 32.,
            'crossing_fraction': float(hits.mean()),
            'median_minutes_among_crossings': float(np.median(crossings)) if len(crossings) else None,
            'minimum_6h_f':np.quantile(paths.min(axis=1),[.05,.5,.95]).tolist(),
            'charge_continuation_delta_f':contribution,
            'horizons': {str(int(round(elapsed[i]*60))): np.quantile(paths[:,i+1], [.05,.5,.95]).tolist()
                         for i in (0,2,5,11,23,35,47,71)}}


def resolve_outcomes(source, archive_path, now):
    with closing(sqlite3.connect(archive_path, timeout=3)) as archive, archive:
        archive.executescript(SCHEMA)
        pending = archive.execute("""SELECT vehicle,generation,parked,regime,horizon,measured_at,target_at
            FROM thermal_twin_outcomes WHERE disposition IS NULL AND target_at <= ?
            ORDER BY target_at LIMIT 100""", (now-thermal.MAX_GAP,)).fetchall()
        for vehicle, generation, parked, regime, horizon, observed, target in pending:
            rows = source.execute("""SELECT * FROM telemetry WHERE car_id=? AND source='tessie_api'
                AND ts>? AND ts<=? ORDER BY ts,id LIMIT 1000""",
                (vehicle,observed,target+min(thermal.MAX_GAP,horizon*20))).fetchall()
            last, outcome, verdict = observed, None, 'missing_target'
            expected = 'passive_level1' if regime=='sustained_level1' else regime
            for stamp, matching in groupby(rows,key=lambda item:item['ts']):
                row=next(matching)
                if (next(matching,None) is not None or not 0 < stamp-last <= thermal.MAX_GAP or not thermal.timestamp_verified(row)
                        or thermal.classify(row) != expected):
                    verdict = 'continuity_lost'
                    break
                last = stamp
                value = thermal.fahrenheit(thermal.number(row['battery_temp_c']))
                if stamp >= target and value is not None:
                    outcome, verdict = value, 'resolved'
                    break
            archive.execute("""UPDATE thermal_twin_outcomes SET actual_at=?,actual_f=?,disposition=?
                WHERE vehicle=? AND generation=? AND parked=? AND regime=? AND horizon=? AND disposition IS NULL""",
                (last if outcome is not None else None,outcome,verdict,vehicle,generation,parked,regime,horizon))


def invalidate_state(archive_path, row, reason):
    with closing(sqlite3.connect(archive_path, timeout=3)) as archive, archive:
        archive.execute("""UPDATE thermal_twin_state SET observed_at=?,regime='',state=?
            WHERE vehicle=? AND observed_at<?""",
            (row['ts'],canonical({'status':'unavailable','reason':reason}),str(row['car_id']),row['ts']))
    return reason


def charging_prefix(source, row):
    columns = ','.join((*thermal.FIELDS,'raw_json'))
    end = row['ts']
    rows = source.execute(f"""SELECT {columns} FROM telemetry WHERE car_id=? AND source='tessie_api'
        AND ts BETWEEN ? AND ? ORDER BY ts,id LIMIT 240""",(row['car_id'],end-2100,end)).fetchall()
    if not rows or rows[-1]['ts'] != end or end-rows[0]['ts'] < 1800:
        return ()
    prefix, previous = [], rows[0]['ts']-1
    for point in rows:
        stamp, pack = point['ts'], thermal.fahrenheit(thermal.number(point['battery_temp_c']))
        if (not 0<stamp-previous<=thermal.MAX_GAP or pack is None or not thermal.timestamp_verified(point)
                or thermal.classify(point)!='passive_level1'):
            return ()
        prefix.append((stamp,pack))
        previous = stamp
    return prefix


def frozen_authoritative_curve(source,row,issued):
    """Get the serving model and causal cached forcing with no forecast refresh."""
    from .winter_board import _gps
    lat,lon=_gps(row['raw_json'])
    entry=source.execute("SELECT value,updated_at FROM system_state WHERE key='winter_weather'").fetchone()
    hours=()
    if entry and lat is not None and lon is not None and entry[1]<=issued and config.get_bool('WEATHER_ENABLED',True):
        key=hashlib.sha256(f'ghost-weather-cell-v1:{round(lat/.05)}:{round(lon/.05)}'.encode()).hexdigest()
        cached=json.loads(entry[0])
        fetched=thermal.number(cached.get('fetched_at'))
        if cached.get('_location_key')==key and fetched is not None and 0<=issued-fetched<=10800:
            hours=cached.get('hours',())
    return thermal_outcomes.select(row,issued,hours)[0]


def candidate_points(report,evidence,curve,target,age,pack,ambient,power,trace,minutes,physics):
    points={}
    if curve is not None:
        served=curve.project(target)[0]
        if served is not None and math.isfinite(served):
            points['authoritative_reference']=(curve.serving_at(target)[1],served,None,None)
    generation=report['generation']
    recovery_f=pack+recovery.change(report['matched_recovery_parameters'],minutes/60.,age,pack,ambient,power)
    points['recovery_form']=(generation,recovery_f,None,None)
    values={'recovery_form':recovery_f,report['physical_model']:physics}
    model=report.get('neural_models',{}).get('neural_residual')
    if model and len(trace)>=2:
        inputs=np.asarray(issue_features(age,pack,ambient,power,trace,minutes,physics))
        lower,upper=np.asarray(model['input_bounds'])
        if np.all(inputs>=lower-.05) and np.all(inputs<=upper+.05):
            first,second=map(np.asarray,model['weights'])
            hidden,output=map(np.asarray,model['bias'])
            adjustment=float((np.maximum(0.,inputs@first+hidden)@second+output).item())
            neural_f=physics+float(np.clip(adjustment,-3.,3.))
            points['neural_residual']=(generation,neural_f,None,None)
            values['neural_residual']=neural_f
    weights={name:weight for name,weight in evidence.get('ensemble_members',{}).items() if weight>0}
    if weights and weights.keys()<=values.keys():
        combined=math.fsum(values[name]*weight for name,weight in weights.items())
        radius=evidence['error_radius_f']
        points['ensemble']=(generation,combined,combined-radius,combined+radius)
    return points


def update_state(source, archive_path, now):
    row = source.execute("""SELECT * FROM telemetry WHERE source='tessie_api' AND ts<=?
        ORDER BY ts DESC,id DESC LIMIT 1""", (now,)).fetchone()
    if row is None or not thermal.timestamp_verified(row):
        return 'unverified'
    regime = thermal.classify(row, now)
    if regime not in thermal.PASSIVE or not recovery.continuous_issue(source, row, regime):
        return invalidate_state(archive_path,row,'unsupported_regime')
    age = recovery.drive_age(row, source)
    session = round(row['ts']-age*3600) if age is not None else None
    preceding = ()
    if regime=='passive_level1':
        recovery_model = recovery.load(str(row['car_id']),regime,int(row['ts']//60),path=archive_path)
        # Match the authoritative recovery window. A confirmed ongoing charge
        # can enter the sustained cohort after that window and a full prefix.
        if age is None or age >= recovery.tracking_hours(recovery_model):
            preceding = charging_prefix(source,row)
    if preceding:
        regime, age = 'sustained_level1', (row['ts']-preceding[0][0])/3600
        boundary = thermal_outcomes.session_at(source,row['car_id'],row['ts'])
        session = round(float(boundary)) if boundary!='drive-boundary-unverified' else None
    elif age is None or age >= recovery.MAX_TRACK/3600:
        return invalidate_state(archive_path,row,'outside_recovery')
    pack = thermal.fahrenheit(thermal.number(row['battery_temp_c']))
    ambient = thermal.fahrenheit(thermal.number(row['outside_temp_c']))
    power = thermal.number(row['charge_input_kw']) if regime in ('passive_level1','sustained_level1') else 0.
    if None in (pack,ambient,power) or not -40 <= pack <= 150 or not -80 <= ambient <= 135:
        return invalidate_state(archive_path,row,'missing_inputs')
    vehicle, stamp = str(row['car_id']), row['ts']
    with closing(sqlite3.connect(archive_path, timeout=3)) as archive, archive:
        archive.executescript(SCHEMA)
        entry = latest(archive, vehicle, regime)
        if not entry:
            return 'awaiting_model'
        report = json.loads(entry[2])
        if report['status']!='shadow':
            return invalidate_state(archive_path,row,report['status'])
        model = Network(*report['physical_parameters'])
        previous = archive.execute("SELECT generation, observed_at, regime, state FROM thermal_twin_state WHERE vehicle=?",
                                   (vehicle,)).fetchone()
        if previous and previous[1] >= stamp:
            return 'unchanged'
        if not preceding:
            prior_observed=source.execute("""SELECT ts,battery_temp_c FROM telemetry
                WHERE car_id=? AND source='tessie_api' AND ts>=? AND ts<?
                ORDER BY ts DESC,id DESC LIMIT 1""",(vehicle,stamp-thermal.MAX_GAP,stamp)).fetchone()
            if prior_observed is not None:
                preceding=[(prior_observed[0],thermal.fahrenheit(thermal.number(prior_observed[1]))),(stamp,pack)]
        if previous and previous[0]==entry[0] and previous[2]==regime and stamp-previous[1] <= thermal.MAX_GAP:
            prior = json.loads(previous[3])
            state, covariance = model.assimilate(np.asarray(prior['estimated_nodes_f']),
                np.asarray(prior['covariance_f2']), (stamp-previous[1])/3600.,
                prior['ambient_f'], prior['input_kw'], pack)
        else:
            state, covariance = model.issue(
                (stamp,age,pack,ambient,power,(),preceding[-2:]),report['adaptive'])
        forecast_state = state if report['adaptive'] else model.initial(pack,ambient,age)[0]
        eligible = {}
        curve = None
        if session is not None and age<=.75:
            existing={item[0] for item in archive.execute("""SELECT horizon FROM thermal_twin_outcomes
                WHERE vehicle=? AND generation=? AND parked=? AND regime=?""",(vehicle,entry[0],session,regime))}
            eligible={int(h):e for h,e in report['horizons'].items()
                      if int(h) not in existing and e['holdout']>=3 and stamp+int(h)*60>now}
            if eligible:
                try:
                    curve=frozen_authoritative_curve(source,row,now)
                except (sqlite3.Error,ValueError,OSError):
                    pass
        payload = {'status': 'shadow', 'generation': entry[0], 'regime': regime, 'observed_at': stamp,
                   'observation': 'Tessie normalized pack channel, including module-extreme midpoint proxy',
                   'measured_pack_f': pack, 'estimated_nodes_f': state.tolist(),
                   'covariance_f2': covariance.tolist(), 'ambient_f': ambient, 'input_kw': power,
                   'scenario': scenarios(model, state, covariance, ambient, power, regime)}
        archive.execute("""INSERT INTO thermal_twin_state VALUES(?,?,?,?,?)
            ON CONFLICT(vehicle) DO UPDATE SET generation=excluded.generation,observed_at=excluded.observed_at,
            regime=excluded.regime,state=excluded.state WHERE excluded.observed_at>thermal_twin_state.observed_at""",
            (vehicle,entry[0],stamp,regime,canonical(payload)))
        for minutes,evidence in eligible.items():
            target=stamp+minutes*60
            forecast = float(model.propagate(forecast_state,minutes/60.,ambient,power)[0])
            added=archive.execute("""INSERT OR IGNORE INTO thermal_twin_outcomes
                (vehicle,generation,parked,regime,horizon,measured_at,issued_at,forecast_f,persistence_f,target_at)
                VALUES(?,?,?,?,?,?,?,?,?,?)""",
                (vehicle,entry[0],session,regime,minutes,stamp,now,forecast,pack,target))
            if added.rowcount:
                archive.execute("INSERT INTO thermal_twin_issue_context VALUES(?,?,?,?,?,?)",
                    (vehicle,entry[0],session,regime,minutes,thermal_outcomes.band(ambient)))
                points=candidate_points(report,evidence,curve,target,age,pack,ambient,power,preceding[-2:],minutes,forecast)
                archive.executemany("INSERT INTO thermal_twin_candidate_issues VALUES(?,?,?,?,?,?,?,?,?,?)",
                    ((vehicle,entry[0],session,regime,minutes,family,*point) for family,point in points.items()))
    return 'updated'


def main():
    import argparse
    parser = argparse.ArgumentParser(description=__doc__)
    operation = parser.add_mutually_exclusive_group()
    operation.add_argument('--fit', action='store_true')
    operation.add_argument('--state', action='store_true')
    operation.add_argument('--replay-cohort', type=Path)
    operation.add_argument('--level1', action='store_true')
    args = parser.parse_args()
    now = time.time()
    with closing(sqlite3.connect(config.DB_PATH.resolve().as_uri()+'?mode=ro',
                                 uri=True,timeout=3)) as source:
        source.row_factory = sqlite3.Row
        if args.replay_cohort:
            _, vehicle, groups = json.loads(args.replay_cohort.read_text())
            print(canonical(refresh(ARCHIVE, vehicle, groups, now)))
        if args.fit or args.level1:
            vehicle, = source.execute("""SELECT car_id FROM telemetry WHERE source='tessie_api' AND ts<=?
                ORDER BY ts DESC,id DESC LIMIT 1""", (now,)).fetchone()
            groups = recovery.collect(source, vehicle, now, thermal, horizons=tuple(h/60 for h in HORIZONS),
                                      include_issue_history=True) if args.fit else {}
            level1 = sustained_level1(source,vehicle,recovery.ROOT/'discovery-v7.json')
            if level1:
                groups['sustained_level1'] = level1
            print(canonical(refresh(ARCHIVE, vehicle, groups, now)))
            try:
                refresh_signal_status(ARCHIVE.parent)
            except (OSError,sqlite3.Error,ValueError) as error:
                print('Signal inventory deferred',type(error).__name__)
        resolve_outcomes(source, ARCHIVE, now)
        print(update_state(source, ARCHIVE, now))


if __name__ == '__main__':
    main()
