"""Continuous archive studies and prospective, production-paired shadow evidence."""
from collections import defaultdict
from contextlib import closing, nullcontext
import hashlib
import json
import math
from pathlib import Path
import random
import sqlite3
import statistics

from ghost_tesla_ai.research_lab import archive, thermal_fit
from ghost_tesla_ai import telemetry_registry as registry
import edge_campaign as campaign
import edge_exploration as exploration
import edge_dense
import edge_failures

PROTOCOL = 'edge-ridge-study-v1'
PHYSICS_BASIS = 'state-dependent-v2'
LEDGER = Path('/var/lib/ghost-tesla-ai/thermal-v5.1-outcomes.sqlite3')
DAY = 86400
SCOPES = {'parked': 'unplugged_passive', 'level1': 'charging_passive'}
# TITAN keeps the archive grid, longer-horizon dynamics and CUDA trajectory work.
HORIZONS = {'h1': 1, 'h3': 3, 'h6': 6}
FAMILIES = {
    'bias': (0,),
    'linear': (0, 1, 2, 3),
    'physics': (0, 1, 2, 4, 5),
    'two_relu': (0, 1, 2, 6, 7),
}
RIDGE = .20
MARGIN = .005
MIN_NEW_DAYS = 4
SCHEMA = """
CREATE TABLE IF NOT EXISTS edge_studies (
 id TEXT PRIMARY KEY REFERENCES jobs(id), scope TEXT NOT NULL, horizon TEXT NOT NULL,
 created REAL NOT NULL, train_end REAL NOT NULL, cutoff REAL NOT NULL, input_hash TEXT NOT NULL UNIQUE,
 spec TEXT NOT NULL, calibration TEXT NOT NULL, interval_rows TEXT NOT NULL, physical TEXT NOT NULL);
CREATE TABLE IF NOT EXISTS edge_shadow_models (
 id TEXT PRIMARY KEY, scope TEXT NOT NULL, horizon TEXT NOT NULL, family TEXT NOT NULL,
 registered REAL NOT NULL, cutoff REAL NOT NULL, source_job TEXT NOT NULL, coefficients TEXT NOT NULL,
 physical TEXT NOT NULL, width REAL, origin TEXT NOT NULL, selection TEXT NOT NULL);
CREATE INDEX IF NOT EXISTS edge_shadow_scope ON edge_shadow_models(scope,horizon,registered);
CREATE TABLE IF NOT EXISTS edge_shadow_issues (
 issue_id INTEGER PRIMARY KEY, model TEXT NOT NULL REFERENCES edge_shadow_models(id),
 vehicle TEXT NOT NULL, session TEXT NOT NULL, scope TEXT NOT NULL, horizon TEXT NOT NULL,
 regime TEXT NOT NULL, issued REAL NOT NULL, observed REAL NOT NULL, target REAL NOT NULL,
 frozen REAL NOT NULL, production_model TEXT NOT NULL, production REAL NOT NULL,
 prediction REAL NOT NULL, width REAL, status TEXT NOT NULL DEFAULT 'PENDING', reason TEXT,
 actual REAL, actual_at REAL, resolved REAL);
CREATE INDEX IF NOT EXISTS edge_shadow_sessions ON edge_shadow_issues(vehicle,session,scope,horizon);
CREATE INDEX IF NOT EXISTS edge_shadow_due ON edge_shadow_issues(status,target);
CREATE TABLE IF NOT EXISTS edge_science_state (key TEXT PRIMARY KEY,value TEXT NOT NULL);
CREATE TABLE IF NOT EXISTS edge_development_inputs (
    job TEXT PRIMARY KEY REFERENCES jobs(id), training TEXT NOT NULL, evaluation TEXT NOT NULL
);
"""

# Keep expanded results in a parallel shadow arm for the same exact production issue.
_shadows = SCHEMA[SCHEMA.index('CREATE TABLE IF NOT EXISTS edge_shadow_issues'):SCHEMA.index('CREATE TABLE IF NOT EXISTS edge_science_state')]
SCHEMA += _shadows.replace('edge_shadow_issues','edge_feature_shadow_issues').replace(
    'edge_shadow_sessions','edge_feature_shadow_sessions').replace('edge_shadow_due','edge_feature_shadow_due')
SCHEMA += '''CREATE TABLE IF NOT EXISTS edge_feature_shadow_inputs (
    issue_id INTEGER PRIMARY KEY REFERENCES edge_feature_shadow_issues(issue_id),
    feature_schema TEXT NOT NULL, availability_cutoff REAL NOT NULL, features TEXT NOT NULL);'''



def encode(value):
    return json.dumps(value, separators=(',', ':'), allow_nan=False)


def digest(value):
    return hashlib.sha256(encode(value).encode()).hexdigest()


def reader(path):
    connection = sqlite3.connect(path.resolve().as_uri() + '?mode=ro', uri=True, timeout=2)
    connection.row_factory = sqlite3.Row
    connection.execute('PRAGMA query_only=ON')
    return closing(connection)


def row_features(row, fit, hours, *, adaptive=False):
    pack, outside, power = row[2:5]
    gap = (pack-outside)/40
    power = power/2
    base = archive.predict(row, fit['rate'], fit['heat'], horizon=hours) + fit['residual']
    response = -math.expm1(-fit['rate']*hours)
    transfer = -gap*response*(abs(gap) if adaptive else 1)
    heating = power*response*(gap if adaptive else 1)
    return [1., gap, power, (pack-50)/40, transfer, heating, max(0., gap), max(0., -gap),
            base, row[-1], int(row[0]//DAY), response]


def predict(row, family, weights):
    return row[8] + math.fsum(row[i]*w for i,w in zip(FAMILIES[family],weights))


def stats(errors):
    return archive.metrics(errors) if errors else None


def training(manifest):
    item = json.loads(manifest)
    archive.validate(item)
    split = thermal_fit.partitions(item)
    if not split or min(map(len,split)) < 5:
        return None
    train, calibration, interval = split
    hours = HORIZONS[item['label']]
    fit = archive.fit(train, item['scope']=='level1', horizon=hours)
    def convert(rows):
        return [row_features(row,fit,hours,adaptive=True) for row in rows]
    return train, calibration, interval, fit, (convert(train),convert(calibration),convert(interval))


def plan(db, archives, ledger, now, version, wire_schema):
    """One batch per meaningfully newer training split. Outcome-only changes reprioritize."""
    pressure = weaknesses(ledger, now)
    rows = archives.execute("""SELECT id,scope,label,manifest FROM archive_replays a WHERE a.id=(
        SELECT b.id FROM archive_replays b WHERE a.scope=b.scope AND a.label=b.label
        ORDER BY b.last_end DESC,b.id LIMIT 1) AND scope IN ('level1','parked') AND label IN ('h1','h3','h6')""")
    queued = 0
    for source in rows:
        scope, horizon = source['scope'],source['label']
        folded = training(source['manifest'])
        if not folded:
            continue
        train, calibration, interval, physical, (fit_rows, select_rows, uncertainty_rows) = folded
        severity = pressure.get((scope,horizon))
        priority = 120 + (10 if horizon=='h1' else 0) + min(30, int(5*severity)) if severity is not None else 115
        db.execute("""UPDATE jobs SET priority=? WHERE state='queued' AND kind='study' AND id IN
            (SELECT id FROM edge_studies WHERE scope=? AND horizon=? AND json_extract(spec,'$.model.protocol')='edge-ridge-study-v1')""",(priority,scope,horizon))
        train_end = max(r[1] for r in train)
        last = db.execute("SELECT max(train_end) FROM edge_studies WHERE scope=? AND horizon=? AND json_extract(spec,'$.model.protocol')=?",(scope,horizon,PROTOCOL)).fetchone()[0]
        if last is not None and len({int(r[0]//DAY) for r in train if r[0]>last}) < MIN_NEW_DAYS:
            continue
        # The phone receives only training features and residual labels. Later partitions stay private.
        wire_rows = [[*r[:8],r[9]-r[8]] for r in fit_rows]
        fingerprint = digest([PROTOCOL,scope,horizon,train,physical])
        identifier = digest([PROTOCOL,fingerprint])
        if db.execute('SELECT 1 FROM edge_studies WHERE id=? OR input_hash=?',(identifier,fingerprint)).fetchone():
            continue
        spec = {'schema': wire_schema,'dataset':source['id'],'kind':'study','scope':scope,'horizon':horizon,
                'model':{'version':version,'protocol':PROTOCOL,'ridge':RIDGE,'families':FAMILIES,
                         'physics_basis':PHYSICS_BASIS},'rows':wire_rows}
        db.execute("""UPDATE jobs SET state='superseded' WHERE kind='study' AND state='queued' AND id IN
            (SELECT id FROM edge_studies WHERE scope=? AND horizon=? AND json_extract(spec,'$.model.protocol')='edge-ridge-study-v1')""",(scope,horizon))
        db.execute("INSERT INTO jobs(id,dataset,kind,profile,priority) VALUES(?,?, 'study',0,?)",
                   (identifier,source['id'],priority))
        db.execute('INSERT INTO edge_studies VALUES(?,?,?,?,?,?,?,?,?,?,?)',
                   (identifier,scope,horizon,now,train_end,max(r[1] for r in interval),fingerprint,
                    encode(spec),encode(select_rows),encode(uncertainty_rows),encode(physical)))
        queued += 1
    return queued


def weaknesses(ledger, now, horizons=HORIZONS):
    """Recent scored production errors, one lexically first issue per drive session."""
    if ledger is None:
        return {}
    grouped = defaultdict(list)
    seen = set()
    by_scope = {v:k for k,v in SCOPES.items()}
    for row in ledger.execute("""SELECT car,session,scenario,label,absolute_error_f FROM thermal_issues
        WHERE status='SCORED' AND resolved_at<=? AND issued_at>=? AND absolute_error_f IS NOT NULL
        AND session<>'drive-boundary-unverified' ORDER BY issued_at,id""",(now,now-30*DAY)):
        scope = by_scope.get(row['scenario'])
        if scope is None or row['label'] not in horizons:
            continue
        key = (scope,row['label'])
        identity = (*key,row['car'],row['session'])
        if identity not in seen:
            seen.add(identity)
            grouped[key].append(row['absolute_error_f'])
    return {key: statistics.mean(values) for key,values in grouped.items() if len(values)>=3}


def certify(spec, solutions):
    """Certify the unique ridge minimizer by the normal-equation residual.

    The normalized Hessian is X'X/n + ridge I. Its minimum eigenvalue is at
    least ridge, so ||gradient||/ridge bounds the coefficient L2 error.
    This repeats neither an optimizer nor a matrix factorization on the Pi.
    """
    if not isinstance(solutions,dict) or solutions.keys()!=FAMILIES.keys():
        raise ValueError('every planned family needs one solution')
    rows = spec['rows']
    bounds = {}
    for family, indices in FAMILIES.items():
        weights = solutions[family]
        if type(weights) is not list or len(weights)!=len(indices) or not all(
                type(w) in (int,float) and -30<=w<=30 for w in weights):
            raise ValueError('invalid ridge coefficients')
        errors = [math.fsum(row[i]*w for i,w in zip(indices,weights))-row[-1] for row in rows]
        gradient = [math.fsum(r[i]*err for r,err in zip(rows,errors))/len(rows)+RIDGE*w
                    for i,w in zip(indices,weights)]
        bound = math.hypot(*gradient)/RIDGE
        if bound>1e-8:
            raise ValueError('ridge stationarity certificate failed')
        bounds[family] = bound
    return bounds


def interval_width(rows, errors):
    by_day = defaultdict(list)
    for row,error in zip(rows,errors):
        by_day[row[10]].append(abs(error))
    maxima = sorted(max(values) for values in by_day.values())
    rank = math.ceil(.9*(len(maxima)+1))
    return (maxima[rank-1] if rank<=len(maxima) else None),len(maxima)


def evaluate(db, job, spec, payload):
    saved = db.execute('SELECT * FROM edge_studies WHERE id=?',(job['id'],)).fetchone()
    solutions = payload.get('solutions')
    bounds = certify(spec,solutions)
    calibration, uncertainty = (json.loads(saved[name]) for name in ('calibration','interval_rows'))
    baseline = stats([r[9]-r[8] for r in calibration])
    metrics = {}
    adaptive = spec['model'].get('physics_basis') == PHYSICS_BASIS
    for family,weights in solutions.items():
        errors = [row[9]-predict(row,family,weights) for row in calibration]
        later_errors = [row[9]-predict(row,family,weights) for row in uncertainty]
        width,days = interval_width(uncertainty,later_errors)
        metrics[family] = {'selection':stats(errors),'interval_half_width_f':width,'interval_days':days,
                           'sensitivity':sensitivity(calibration,family,weights,adaptive=adaptive)}
    chosen = min(FAMILIES,key=lambda name:(metrics[name]['selection']['mae_f'],len(FAMILIES[name]),name))
    selected = metrics[chosen]
    eligible = (selected['selection']['mae_f'] < baseline['mae_f']-MARGIN and
                abs(selected['selection']['bias_actual_minus_forecast_f']) <= 1.5)
    comparison = {}
    if spec.get('horizon')=='h6':
        persistence=stats([r[9]-(50+40*r[3]) for r in calibration])
        comparison['selection_persistence']=persistence
        eligible=eligible and selected['selection']['mae_f']+.05<persistence['mae_f']
    return {'validation':'PI_RIDGE_CERTIFIED','prospective_eligible':eligible,'selected_family':chosen,
            'selection_baseline':baseline,'families':metrics,'coefficient_error_bounds':bounds,**comparison,
            'metrics':{'calibration':{'candidate':selected['selection'],'physical_baseline':baseline}}}


def sensitivity(rows, family, weights, *, adaptive=False):
    # Report local residual sensitivity for normalized pack gradient, power, and pack itself.
    slopes = dict(zip(FAMILIES[family],weights))
    gap = [abs(slopes.get(1,0)-slopes.get(4,0)*r[11]*(2*abs(r[1]) if adaptive else 1)
               + (slopes.get(5,0)*r[2]*r[11] if adaptive else 0)
               + (slopes.get(6,0) if r[1]>0 else -slopes.get(7,0) if r[1]<0 else 0)) for r in rows]
    power = [abs(slopes.get(2,0)+slopes.get(5,0)*r[11]*(r[1] if adaptive else 1)) for r in rows]
    return {'pack_ambient_gradient':statistics.mean(gap),'charge_power':statistics.mean(power),
            'initial_pack':abs(slopes.get(3,0))}


def register(db, scope, horizon, family, source, coefficients, physical, width, selection, cutoff, now, origin):
    expanded=origin=='mobile feature campaign'
    issues='edge_feature_shadow_issues' if expanded else 'edge_shadow_issues'
    previous = db.execute("""SELECT id,registered,cutoff,origin FROM edge_shadow_models WHERE scope=? AND horizon=?
                            AND (origin='mobile feature campaign')=?
                            ORDER BY registered DESC,id LIMIT 1""",(scope,horizon,expanded)).fetchone()
    if previous:
        issued = db.execute(f'SELECT 1 FROM {issues} WHERE model=? LIMIT 1',(previous['id'],)).fetchone()
        # An unused bootstrap may give way to the first completed study before
        # any forecast has been issued under that bootstrap.
        unexposed_bootstrap = (previous['origin']=='mobile legacy calibration bootstrap'
                               and origin=='mobile ridge batch' and not issued and cutoff>=previous['cutoff'])
        if not unexposed_bootstrap and (cutoff<=previous['cutoff'] or now-previous['registered']<14*DAY or db.execute(
                f"SELECT 1 FROM {issues} WHERE model=? AND status='PENDING' LIMIT 1",(previous['id'],)).fetchone()):
            return False
    return bool(db.execute("""INSERT OR IGNORE INTO edge_shadow_models VALUES(?,?,?,?,?,?,?,?,?,?,?,?)""",(
        digest([source,family]),scope,horizon,family,now,cutoff,source,encode(coefficients),
        encode(physical),width,origin,encode(selection))).rowcount)


def activate(db, archives, now):
    """Freeze the best eligible batch on the newest completed study, without reading holdout scores."""
    for row in db.execute("""SELECT j.*,s.physical,s.cutoff,s.spec FROM jobs j JOIN edge_studies s ON s.id=j.id
                           WHERE j.state='finished' AND json_extract(j.receipt,'$.prospective_eligible')=1
                           ORDER BY j.submitted DESC,j.id""").fetchall():
        receipt = json.loads(row['receipt'])
        if not receipt['prospective_eligible']:
            continue
        family = receipt['selected_family']
        selected = receipt['families'][family]
        model=json.loads(row['spec'])['model']
        settings={**selected['selection'],'physics_basis':model.get('physics_basis')}
        source='mobile ridge batch'
        if model.get('protocol')==campaign.PROTOCOL:
            settings.update(feature_schema=model['feature_schema'],campaign=model['campaign'],
                            definition=model['families'][family],physics_basis=PHYSICS_BASIS)
            source='mobile feature campaign'
        register(db,receipt['scope'],receipt['horizon'],family,row['id'],
                 json.loads(row['result'])['solutions'][family],json.loads(row['physical']),
                 selected['interval_half_width_f'],settings,row['cutoff'],now,source)
    # Bootstrap the existing six-unit work only where calibration justified a prospective arm.
    # It remains distinct from new families and does not rely on its historical holdout.
    chosen = {}
    for row in db.execute("""SELECT * FROM jobs WHERE kind='train' AND state='finished'
                          AND json_extract(receipt,'$.tier') IS NOT 'A' ORDER BY submitted DESC,id"""):
        r = json.loads(row['receipt'])
        key = (r['scope'],r['horizon'])
        if key[1] not in HORIZONS:
            continue
        scores = r['metrics']['calibration']
        c,b = scores['candidate'],scores['physical_baseline']
        if c['mae_f'] >= b['mae_f']-MARGIN or abs(c['bias_actual_minus_forecast_f'])>1.5:
            continue
        if key not in chosen or c['mae_f'] < chosen[key][0]['mae_f']:
            chosen[key] = c,row
    for (scope,horizon),(c,row) in chosen.items():
        if db.execute("SELECT 1 FROM edge_shadow_models WHERE scope=? AND horizon=? AND origin<>'mobile feature campaign'",
                      (scope,horizon)).fetchone():
            continue
        source = archives.execute('SELECT manifest FROM archive_replays WHERE id=?',(row['dataset'],)).fetchone()
        item = json.loads(source[0])
        train, _, _ = thermal_fit.partitions(item)
        fit = archive.fit(train,scope=='level1',horizon=HORIZONS[horizon])
        register(db,scope,horizon,'legacy_relu',row['id'],json.loads(row['result'])['weights'],
                 fit,None,c,max(r[1] for r in item['rows']),now,'mobile legacy calibration bootstrap')


def finite(value, low, high):
    return type(value) in (int,float) and low <= value <= high


def shadow_prediction(model, telemetry, start, target, additional=None):
    pack = telemetry.get('battery_temp_c')
    ambient = telemetry.get('outside_temp_c')
    power = telemetry.get('charge_input_kw') if model['scope']=='level1' else 0.
    if not finite(pack,-70,65) or not finite(ambient,-70,65) or not finite(power,0,2):
        return None
    if model['scope']=='level1' and power<=.15:
        return None
    physical = json.loads(model['physical'])
    if telemetry.get('ts') != start:
        return None
    pack, ambient = pack*1.8+32, ambient*1.8+32
    # Start at the same retained observation used by production, then project
    # to the exact production target. The measured issue lag is bounded below.
    hours = (target-start)/3600
    settings=json.loads(model['selection'])
    adaptive = settings.get('physics_basis')==PHYSICS_BASIS
    row = row_features([start,target,pack,ambient,power,0],physical,hours,adaptive=adaptive)
    weights = json.loads(model['coefficients'])
    if 'feature_schema' in settings and settings['feature_schema'] != registry.VERSION:
        return None
    if settings.get('feature_schema')==registry.VERSION:
        if additional is None:return None
        adjustment=campaign.forecast(settings['definition'],row[:8]+additional,weights)
        if adjustment is None:return None
        prediction=row[8]+adjustment
    elif model['family']=='legacy_relu':
        z = (row[1],row[2],row[3])
        prediction = row[8]+weights[-1]+math.fsum(weights[24+j]*max(0,weights[4*j+3]+
                       math.fsum(weights[4*j+i]*z[i] for i in range(3))) for j in range(6))
    else:
        prediction = predict(row,model['family'],weights)
    forcing = ambient-pack+physical['heat']*power/physical['rate']
    regime = 'warming' if forcing>1 else 'cooling' if forcing<-1 else 'near_equilibrium'
    return (prediction,regime) if finite(prediction,-100,150) else None


def freeze(db, ledger, now, features=None, *, expanded=False, decisions=None):
    issues='edge_feature_shadow_issues' if expanded else 'edge_shadow_issues'
    decisions = decisions if decisions is not None else defaultdict(int)
    models = {}
    for row in db.execute("SELECT * FROM edge_shadow_models WHERE (origin='mobile feature campaign')=? ORDER BY registered DESC,id",
                          (expanded,)):
        models.setdefault((SCOPES[row['scope']],row['horizon']),row)
    if not models:
        decisions['no_candidates'] += 1
        return 0
    inserted = 0
    for issue in ledger.execute("""SELECT * FROM thermal_issues WHERE status='PENDING'
        AND issued_at BETWEEN ? AND ? AND target_at>? AND actual_f IS NULL AND actual_at IS NULL
        AND scenario IN ('unplugged_passive','charging_passive') AND label IN ('h1','h3','h6')
        ORDER BY issued_at,id LIMIT 64""",(now-150,now,now+300)):
        model = models.get((issue['scenario'],issue['label']))
        decisions['examined'] += 1
        if model is None:
            decisions['no_scope_horizon_model'] += 1
            continue
        if (not model['cutoff'] < issue['observed_at'] <= issue['issued_at'] or
                model['registered']>issue['issued_at'] or issue['session']=='drive-boundary-unverified'
                or issue['issued_at']-issue['observed_at']>120
                or issue['window_end']!=issue['target_at']
                or abs(issue['target_at']-issue['issued_at']-3600*HORIZONS[issue['label']])>1):
            decisions['issue_timing_or_session'] += 1
            continue
        try:
            obs = json.loads(issue['telemetry'])
            served = json.loads(issue['predictions']).get('served')
            if not isinstance(obs, dict):
                raise ValueError('invalid production telemetry')
        except (ValueError, TypeError, AttributeError):
            decisions['invalid_issue_payload'] += 1
            continue
        expected_state = 'passive_level1' if model['scope']=='level1' else 'parked_unplugged'
        if (issue['observed_state']!=expected_state or obs.get('source')!='tessie_api'
                or not isinstance(served,list) or len(served)!=2 or served[0]!=issue['served_model']
                or not finite(served[1],-100,150)):
            decisions['production_pair_ineligible'] += 1
            continue
        evidence=(registry.sample_features(features,registry.identity(issue['car']),issue['observed_at'],issue['issued_at'])
                  if expanded and features is not None else None)
        candidate = shadow_prediction(model,obs,issue['observed_at'],issue['target_at'],evidence)
        if candidate is None:
            decisions['missing_or_incompatible_model_inputs'] += 1
            continue
        prediction,regime = candidate
        # The first qualifying issue per vehicle/drive session/scope/horizon is
        # the evidence unit across model versions. Never replace a bad outcome.
        if db.execute(f"""SELECT 1 FROM {issues} WHERE vehicle=? AND scope=? AND horizon=?
            AND (session=? OR target>=?) LIMIT 1""",(issue['car'],model['scope'],model['horizon'],
                                                   issue['session'],issue['observed_at'])).fetchone():
            decisions['overlapping_or_repeated_session'] += 1
            continue
        added = db.execute(f"""INSERT OR IGNORE INTO {issues}
            (issue_id,model,vehicle,session,scope,horizon,regime,issued,observed,target,frozen,production_model,
             production,prediction,width) VALUES(?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)""",(
            issue['id'],model['id'],issue['car'],issue['session'],model['scope'],model['horizon'],regime,
            issue['issued_at'],issue['observed_at'],issue['target_at'],now,served[0],served[1],prediction,model['width'])).rowcount
        if added and expanded:
            db.execute('INSERT INTO edge_feature_shadow_inputs VALUES(?,?,?,?)',
                       (issue['id'],registry.VERSION,issue['issued_at'],encode(dict(zip(registry.MODEL_FEATURES,evidence)))))
        inserted += added
        decisions['frozen'] += added
    return inserted


def score(db, ledger, now, *, expanded=False):
    issues='edge_feature_shadow_issues' if expanded else 'edge_shadow_issues'
    scored = 0
    for saved in db.execute(f"""SELECT * FROM {issues} WHERE status='PENDING' AND target<=?
                            ORDER BY target LIMIT 128""",(now,)).fetchall():
        issue = ledger.execute('SELECT * FROM thermal_issues WHERE id=?',(saved['issue_id'],)).fetchone()
        if not issue or issue['status'] not in ('SCORED','EXCLUDED'):
            # Give the authoritative outcome service ample time to reconcile.
            if now - saved['target'] >= 2 * DAY:
                db.execute(f"""UPDATE {issues} SET status='EXCLUDED', reason=?, resolved=?
                    WHERE issue_id=? AND status='PENDING'""",
                    ('production outcome unresolved after 48 hours', now, saved['issue_id']))
            continue
        served = json.loads(issue['predictions']).get('served')
        matched = (issue['car']==saved['vehicle'] and issue['session']==saved['session']
                   and issue['observed_at']==saved['observed'] and issue['issued_at']==saved['issued']
                   and issue['target_at']==saved['target'] and issue['window_end']==saved['target']
                   and served==[saved['production_model'],saved['production']])
        actual, at, resolved = (issue[k] for k in ('actual_f','actual_at','resolved_at'))
        eligible = (matched and issue['status']=='SCORED' and finite(actual,-100,150)
                    and isinstance(at,(float,int)) and saved['frozen']<at<=now and abs(at-saved['target'])<=300
                    and isinstance(resolved,(float,int)) and max(at,saved['target'])<=resolved<=now)
        if eligible:
            db.execute(f"""UPDATE {issues} SET status='SCORED',actual=?,actual_at=?,resolved=?
                       WHERE issue_id=? AND status='PENDING'""",(actual,at,resolved,saved['issue_id']))
            scored += 1
        else:
            reason = ('production identity changed' if not matched else
                      ('production outcome excluded: '+str(issue['reason'] or 'unspecified')) if issue['status']=='EXCLUDED'
                      else 'production outcome timing or ground truth ineligible')
            db.execute(f"""UPDATE {issues} SET status='EXCLUDED',reason=?,resolved=?
                       WHERE issue_id=? AND status='PENDING'""",(
                       reason,now,saved['issue_id']))
    return scored


def paired_summary(rows):
    edge = [row['actual']-row['prediction'] for row in rows]
    prod = [row['actual']-row['production'] for row in rows]
    diffs = [abs(b)-abs(a) for a,b in zip(edge,prod)]
    by_day = defaultdict(list)
    for row,diff in zip(rows,diffs):
        by_day[int(row['issued']//DAY)].append(diff)
    interval = None
    if len(by_day)>=5:
        blocks = list(by_day.values())
        rng = random.Random(90712)
        draws = sorted(statistics.mean(x for block in rng.choices(blocks,k=len(blocks)) for x in block) for _ in range(512))
        interval = [draws[12],draws[499]]
    covered = [abs(err)<=row['width'] for err,row in zip(edge,rows) if row['width'] is not None]
    return {'samples':len(rows),'days':len(by_day),'candidate':stats(edge),'production':stats(prod),
            'mae_improvement_f':statistics.mean(diffs) if diffs else None,'day_block_bootstrap_95_f':interval,
            'interval_samples':len(covered),'interval_coverage':statistics.mean(covered) if covered else None}


def summarize(db, now=None):
    cohorts = defaultdict(list)
    after = now-90*DAY if now is not None else 0
    for row in db.execute("""SELECT * FROM edge_shadow_issues WHERE status='SCORED' AND issued>=?
                             UNION ALL SELECT * FROM edge_feature_shadow_issues WHERE status='SCORED' AND issued>=?
                             ORDER BY target""",(after,after)):
        key = (row['model'],row['scope'],row['horizon'],row['regime'],row['production_model'])
        cohorts[key].append(row)
    return {'studies':dict(db.execute("SELECT state,count(*) FROM jobs WHERE kind='study' GROUP BY state")),
            'shadow_models':[dict(r) for r in db.execute("""SELECT id,scope,horizon,family,registered,
                source_job,width,origin FROM edge_shadow_models m WHERE id=(SELECT b.id FROM edge_shadow_models b
                   WHERE b.scope=m.scope AND b.horizon=m.horizon AND
                   (b.origin='mobile feature campaign')=(m.origin='mobile feature campaign')
                   ORDER BY b.registered DESC,b.id LIMIT 1)
                ORDER BY registered DESC,id""")],
            'campaigns':[dict(r) for r in db.execute('''SELECT json_extract(s.spec,'$.model.campaign') campaign,
                j.state,count(*) jobs FROM edge_studies s JOIN jobs j ON j.id=s.id
                WHERE json_extract(s.spec,'$.model.campaign') IS NOT NULL GROUP BY 1,2''')],
            'registered_generations':db.execute('SELECT count(*) FROM edge_shadow_models').fetchone()[0],
            'issues':dict(db.execute("SELECT status,count(*) FROM edge_shadow_issues GROUP BY status")),
            'expanded_issues':dict(db.execute('SELECT status,count(*) FROM edge_feature_shadow_issues GROUP BY status')),
            'paired':[{'model':k[0],'scope':k[1],'horizon':k[2],'regime':k[3],
                       'production_model':k[4],**paired_summary(rows)} for k,rows in sorted(cohorts.items())],
            'last_cycle':dict(db.execute("SELECT key,value FROM edge_science_state"))}


def cycle(db, archives, ledger, now, version, wire_schema, *, features=None, vehicle=None, sparse_path=None,
          failure_evidence=None, writer=None):
    # Each phase commits atomically; release the writer between independent phases.
    if writer is None:
        writer = lambda _owner: nullcontext(db)
    with writer('science_base_plan') as db:
        planned = db.execute("SELECT value FROM edge_science_state WHERE key='planned_at'").fetchone()
        queued = 0
        if planned is None or now-float(planned[0])>=300:
            queued = plan(db,archives,ledger,now,version,wire_schema)
            db.execute("INSERT OR REPLACE INTO edge_science_state VALUES('planned_at',?)",(str(now),))
    expanded=0
    with writer('science_feature_plan') as db:
        feature_plan=db.execute("SELECT value FROM edge_science_state WHERE key='feature_planned_at'").fetchone()
        if features is not None and (not feature_plan or now-float(feature_plan[0])>=900):
            expanded=campaign.plan(db,archives,features,vehicle,now,version,wire_schema,
                                  __import__(__name__))
            db.execute("INSERT OR REPLACE INTO edge_science_state VALUES('feature_planned_at',?)",(str(now),))
    with writer('science_exploration') as db:
        exploratory = exploration.plan(db, archives, now, version, wire_schema, __import__(__name__),
                                       weaknesses(ledger, now, archive.HORIZONS),sparse_path)
        estimate=edge_failures.cost(db,now)
        if sparse_path:
            evidence=edge_failures.questions(ledger,now) if failure_evidence is None else failure_evidence
            remaining={}
            reserved=set.union(*(exploration.sealed_days(archives,'level1',label,DAY) for label in ('h3','h6')))
            for label in ('h6','h3'):
                question=evidence.get(('charging_passive',label))
                if not question:
                    remaining[label]={'reason':'Fewer than two verified matured sessions'}
                    continue
                detail=remaining[label]={'question':question}
                if estimate['estimated_pending_compute_s']<max(1,estimate['target_compute_s']):
                    exploratory+=edge_dense.plan(db,sparse_path.parent,reserved,now,version,wire_schema,
                                                 __import__(__name__),HORIZONS[label],question,detail)
            db.execute("INSERT OR REPLACE INTO edge_science_state VALUES('failure_questions',?)",
                       (encode({'at':now,'long_charging':remaining}),))
        db.execute("INSERT OR REPLACE INTO edge_science_state VALUES('compute_backlog',?)",
                   (encode(edge_failures.cost(db,now)),))
    with writer('science_shadow') as db:
        activate(db,archives,now)
        baseline_checks, expanded_checks = defaultdict(int), defaultdict(int)
        frozen = freeze(db,ledger,now,features,decisions=baseline_checks) if ledger is not None else 0
        scored = score(db,ledger,now) if ledger is not None else 0
        if ledger is not None:
            frozen += freeze(db,ledger,now,features,expanded=True,decisions=expanded_checks)
            scored += score(db,ledger,now,expanded=True)
        values = {'at':str(now),'ledger':'read-only available' if ledger is not None else 'unavailable',
                  'queued':str(queued+expanded+exploratory),'frozen':str(frozen),'scored':str(scored)}
        for name, checks in (('shadow_last_checks', baseline_checks), ('expanded_shadow_last_checks', expanded_checks)):
            if checks:
                values[name] = encode({'at': now, **checks})
        db.executemany('INSERT OR REPLACE INTO edge_science_state VALUES(?,?)',values.items())
