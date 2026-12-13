"""Bounded development-only studies on the enrolled mobile ridge protocol."""
import json
import math
import statistics
from collections import Counter

from ghost_tesla_ai.research_lab import archive, thermal_fit
import edge_campaign as campaign
import edge_sparse as sparse
import edge_dense


POLICY = 'blocked-residual-development-v1'
CALIBRATION_DAYS = 5
MIN_TRAIN_DAYS = 5
PREFETCH_SECONDS = 300
MAX_PENDING = 32

BASIS = {
    'linear': [0, 1, 2, 3],
    'transfer': [0, 1, 2, 3, 4],
    'hinges': [0, 1, 2, 3, 6, 7],
}


def origins(development, day, block_size=CALIBRATION_DAYS):
    days = sorted({int(row[0] // day) for row in development})
    # Non-overlapping evaluation blocks anchored from the start of the archive.
    for offset in range(MIN_TRAIN_DAYS, len(days) - block_size + 1, block_size):
        start = days[offset] * day
        block = set(days[offset:offset + block_size])
        train = [row for row in development if row[1] < start]
        test = [row for row in development if int(row[0] // day) in block]
        if len({int(row[0] // day) for row in train}) >= MIN_TRAIN_DAYS:
            yield train, test


def families(charging, parent=None):
    basis = {**BASIS, 'transfer_heat': [0, 1, 2, 3, 4, 5]} if charging else BASIS
    control = {'control': {'indices': BASIS['linear'], 'ridge': .2}}
    if parent:
        indices = parent['indices']
        return {**control, 'local_lower': {'indices': indices, 'ridge': parent['ridge'] / math.sqrt(2)},
                'local_upper': {'indices': indices, 'ridge': parent['ridge'] * math.sqrt(2)}}
    strengths = (('low', .08), ('high', 1.0)) if charging else (('low', .08), ('mid', .25), ('high', 1.0))
    return {**control, **{
        f'{name}_{strength}': {'indices': indices, 'ridge': penalty}
        for name, indices in basis.items()
        for strength, penalty in strengths
    }}


def prefetch(db, now):
    completed = [row[0] for row in db.execute("""SELECT submitted FROM jobs
        WHERE kind='study' AND state='finished' AND submitted>? ORDER BY submitted""", (now-1800,))]
    worker = db.execute("""SELECT capabilities FROM workers
        WHERE seen>? AND json_extract(capabilities,'$.feature_schema')=?
        ORDER BY seen DESC LIMIT 1""", (now-120, campaign.registry.VERSION)).fetchone()
    if worker is None:
        return 1
    tier = json.loads(worker[0]).get('tier', 0)
    if not tier:
        return 1
    gaps = [b-a for a, b in zip(completed, completed[1:]) if 0 < b-a <= 120]
    service_seconds = statistics.median(gaps) if gaps else (30 if tier < 3 else 15)
    return min(MAX_PENDING, max(2, math.ceil(PREFETCH_SECONDS/service_seconds)))


def sealed_days(archives, scope, label, day):
    """Read sealed evidence with bounded SQLite contention recovery."""
    import sqlite3
    import time

    for attempt in range(3):
        try:
            manifests = archives.execute(
                "SELECT manifest FROM archive_replays WHERE scope=? AND label=?",
                (scope, label)
            ).fetchall()
            break
        except sqlite3.OperationalError as error:
            message = str(error).lower()
            if attempt == 2 or not (
                "locked" in message or "busy" in message
            ):
                raise
            time.sleep((0.15, 0.35)[attempt])

    sealed = set()
    for manifest, in manifests:
        split = thermal_fit.partitions(json.loads(manifest))
        if split:
            for row in split[2]:
                sealed.update(
                    range(int(row[0]//day), int(row[1]//day)+1)
                )
    return sealed


def desktop_baseline(agenda_path):
    if not agenda_path:
        return None
    try:
        document = json.loads(agenda_path.read_text(encoding='utf-8'))
        for arm in document['arms']:
            if arm.get('tier') != 'A':
                continue
            for job in arm['jobs'].values():
                config = job['config']
                if config.get('family') != 'single' or not config.get('calibration') or not job.get('verification'):
                    continue
                visits = arm['manifest']['visits']
                days = sorted({int(v['rows'][0][0]//archive.DAY) for v in visits})
                historical_test_days = max(3,len(days)//4)
                boundary = days[-historical_test_days-9]*archive.DAY
                fit_end = max(v['rows'][-1][0] for v in visits if v['rows'][-1][0]<boundary)
                rate, heat = job['verification']['parameters']
                if .008 <= rate <= .30 and 0 <= heat <= 4:
                    return {'job':job['id'],'dataset':arm['dataset'],'fit_end':fit_end,
                            'rate':rate,'heat':heat,'residual':0.}
    except (OSError, ValueError, KeyError, TypeError, IndexError):
        pass
    return None


def append_job(db, key, dataset, item, model, rows, evaluation, physical, now, train_end, test_end, science, wire_schema):
    spec = {'schema':wire_schema, 'dataset':dataset, 'kind':'study', 'scope':item['scope'],
            'horizon':item['label'], 'model':model, 'rows':rows}
    priority = {'desktop-residual':138,'residual-penalty-followup':133}.get(model['campaign'],118)
    if model['evidence_contract'] == sparse.POLICY:
        priority = 140
    db.execute("INSERT INTO jobs(id,dataset,kind,profile,priority) VALUES(?,?,'study',0,?)",
               (key, dataset, priority))
    db.execute('INSERT INTO edge_studies VALUES(?,?,?,?,?,?,?,?,?,?,?)',
               (key, item['scope'],item['label'],now,train_end,test_end,key,science.encode(spec),
                science.encode(evaluation),'[]',science.encode(physical)))


def neural_followup(db, parent, dataset, item, baseline, train, test, now, version, wire_schema, science):
    """Compare the phone's existing Huber-trained neural family on matched dates."""
    if item['label'] != 'h6' or db.execute("""SELECT 1 FROM edge_studies
        WHERE scope=? AND horizon=? AND json_extract(spec,'$.model.campaign')='robust-neural'""",
        (item['scope'],item['label'])).fetchone():
        return 0
    settings = {'width':6,'epochs':64,'learning_rate':.012,'regularization':.02}
    key = science.digest([POLICY,'robust-neural',parent,settings])
    model = {**settings,'seed':int(key[:7],16),'version':version,'campaign':'robust-neural',
             'purpose':'exploratory','tier':'A','policy':POLICY,'parent':parent,
             'question':'Does a Huber-trained neural residual transfer better than the matched ridge study at six hours?',
             'verification':'Pi optimizer reproduction and forward replay',
             'stopping_rule':'Complete 64 full-cohort gradient steps'}

    def convert(row):
        base = science.row_features(row,baseline,6,adaptive=True)
        return [*base[1:4],base[8],base[9]]

    spec = {'schema':wire_schema,'dataset':dataset,'kind':'train','scope':item['scope'],
            'horizon':item['label'],'model':model,'rows':[convert(row) for row in train]}
    db.execute("INSERT INTO jobs(id,dataset,kind,profile,priority) VALUES(?,?,'train',0,145)",(key,dataset))
    db.execute('INSERT INTO edge_studies VALUES(?,?,?,?,?,?,?,?,?,?,?)',
               (key,item['scope'],item['label'],now,train[-1][1],test[-1][1],key,science.encode(spec),
                science.encode([convert(row) for row in test]),'[]',science.encode(baseline)))
    db.execute('INSERT INTO edge_development_inputs VALUES(?,?,?)',
               (key,science.encode(train),science.encode(test)))
    return 1


def plan(db, archives, now, version, wire_schema, science, pressure=None, sparse_path=None):
    queued = db.execute("""SELECT count(*) FROM jobs WHERE state IN ('queued','leased')
        AND (kind='study' OR id IN (SELECT id FROM edge_development_inputs))""").fetchone()[0]
    target = prefetch(db, now)
    reasons = Counter()
    created = 0
    if queued < target and sparse_path:
        created = edge_dense.plan(db,sparse_path.parent,sealed_days(archives,'level1','h1',science.DAY),
                                  now,version,wire_schema,science)
    sources = [dict(row) for row in archives.execute("""SELECT a.id,a.manifest,a.scope,a.label FROM archive_replays a WHERE a.id=(
        SELECT b.id FROM archive_replays b WHERE a.scope=b.scope AND a.label=b.label
        ORDER BY b.last_end DESC,b.id LIMIT 1) ORDER BY a.label,a.scope""")]
    sparse_reserved = {}
    if sparse_path and sparse_path.is_file():
        try:
            small = json.loads(sparse_path.read_text(encoding='utf-8'))
            if small['policy'] == sparse.POLICY:
                sparse_reserved = small['reserved_days']
            if sparse_reserved and 0 <= now-small['at'] <= 2*3600:
                existing = {(entry['scope'],entry['label']) for entry in sources}
                for item in small['cohorts']:
                    if (item['scope'],item['label']) not in existing:
                        sources.append({'id':archive.digest([sparse.POLICY,item]),'scope':item['scope'],
                                        'label':item['label'],'manifest':item,'sparse':True})
        except (OSError, ValueError, TypeError, KeyError):
            reasons['invalid sparse evidence snapshot'] += 1
    pressure = pressure or {}
    desktop = desktop_baseline(sparse_path.with_name('titan-discovery-agenda.json') if sparse_path else None)
    for source in sorted(sources,key=lambda row:(not row.get('sparse'),-pressure.get((row['scope'],row['label']),0))):
        # A day reserved by an earlier archive remains reserved after that archive rolls.
        sealed = sealed_days(archives,source['scope'],source['label'],science.DAY)
        sealed.update(sparse_reserved.get(f"{source['scope']}/{source['label']}",()))
        if source.get('sparse'):
            item = source['manifest']
            qualified = item['rows']
            block_size = 3
        else:
            item = json.loads(source['manifest'])
            archive.validate(item)
            split = thermal_fit.partitions(item)
            if split is None:
                reasons['insufficient blocked days'] += 1
                continue
            qualified = [*split[0],*split[1]]
            block_size = CALIBRATION_DAYS
        development = [row for row in qualified
                       if all(day not in sealed for day in range(int(row[0]//science.DAY),int(row[1]//science.DAY)+1))]
        reasons['visits excluded by current or prior reserved dates'] += len(qualified)-len(development)
        folds = list(origins(development, science.DAY,block_size))
        if not folds:
            reasons['insufficient development days'] += 1
        prior = None
        for train, test in folds:
            charging = item['scope'] == 'level1'
            hours = archive.HORIZONS[item['label']]
            physical = archive.fit(train, charging, horizon=hours)
            designs = [('rolling-residual', families(charging), None, physical, train, None)]
            if prior:
                parent, definition = prior
                designs.append(('residual-penalty-followup', families(charging, definition), parent, physical, train, None))
            if charging and desktop:
                later = [row for row in train if row[0]>desktop['fit_end']]
                if len({int(row[0]//science.DAY) for row in later})>=MIN_TRAIN_DAYS:
                    designs.append(('desktop-residual',families(True),desktop['job'],desktop,later,desktop))
            prior = None
            for name, models, parent, baseline, fit_rows, upstream in designs:
                # The experiment identity follows the observations and design,
                # even if an archive refresh changes only its reserved holdout.
                identity = [POLICY,item['scope'],item['label'],fit_rows,test,models]
                if upstream:
                    identity.append(upstream)
                key = science.digest(identity)
                existing = db.execute('SELECT receipt FROM jobs WHERE id=?', (key,)).fetchone()
                if existing is not None:
                    reasons['experiment already assigned'] += 1
                    if upstream and existing[0] and queued+created < target:
                        created += neural_followup(db,key,source['id'],item,baseline,fit_rows,test,
                                                   now,version,wire_schema,science)
                    if name == 'rolling-residual' and existing[0]:
                        receipt = json.loads(existing[0])
                        winner = receipt['selected_family']
                        control = receipt['families']['control']['selection']['day_balanced_mae_f']
                        score = receipt['families'][winner]['selection']['day_balanced_mae_f']
                        if score + .05 < control:
                            prior = key, models[winner]
                    continue
                if queued + created >= target:
                    reasons['prefetch target reached'] += 1
                    continue
                def convert(row):
                    base = science.row_features(row,baseline,hours,adaptive=True)
                    return [base[:8]+[None]*len(campaign.EXTRA),*base[8:11]]

                training, evaluation = ([convert(row) for row in fold] for fold in (fit_rows,test))
                rows = [[*x, actual-base] for x,base,actual,_ in training]
                model = {'version':version, 'protocol':campaign.PROTOCOL, 'feature_schema':campaign.registry.VERSION,
                         'campaign':name, 'purpose':'exploratory', 'tier':'A', 'policy':POLICY,
                         'evidence_contract':sparse.POLICY if source.get('sparse') else 'strict-archive-replay',
                         'required':[], 'columns':campaign.COLS, 'families':models, 'parent':parent,
                         'question': ('Does a phone-fitted residual improve the verified desktop thermal baseline on later visits?' if upstream
                                      else 'Does a locally adjusted ridge penalty transfer to the next date block?' if parent
                                      else 'Do nonlinear thermal residual bases improve forward replay over a linear control?'),
                         'partitions':{'train_days':len({row[-1] for row in training}),
                                       'evaluation_days':len({row[-1] for row in evaluation}),
                                       'evaluation_from':test[0][0], 'evaluation_through':test[-1][1],
                                       'reserved_days':len(sealed)},
                         'budget_fits':len(models), 'verification':'Pi ridge stationarity and chronological replay',
                         'stopping_rule':'Finish each declared fit once',
                         'comparison_margin_f':.05}
                if upstream:
                    model['upstream_fit_end'] = upstream['fit_end']
                    model['upstream_dataset'] = upstream['dataset']
                append_job(db,key,source['id'],item,model,rows,evaluation,baseline,now,fit_rows[-1][1],
                           test[-1][1],science,wire_schema)
                db.execute('INSERT INTO edge_development_inputs VALUES(?,?,?)',
                           (key,science.encode(fit_rows),science.encode(test)))
                created += 1
    report = {'at':now, 'created':created, 'pending':queued+created, 'target':target,
              'reasons':dict(reasons)}
    db.execute("INSERT OR REPLACE INTO edge_science_state VALUES('exploration',?)", (science.encode(report),))
    return created
