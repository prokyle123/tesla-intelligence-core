from __future__ import annotations
import argparse, fcntl, json, math, os, time
from collections import Counter
from pathlib import Path
import numpy as np
from sklearn.metrics import mean_absolute_error, mean_squared_error, r2_score
from . import config, db
from .features import MODEL_SPECS, V3_FEATURES, FEATURE_VERSION, build_dataset
from .backends.sklearn_histgb import SklearnHistGBBackend
from .model_evaluation import (
    baseline_predictions, coverage, dataset_fingerprint, day_count, error_stats,
    genuine_improvement, independent_rows, purged_train_end,
)

LOCK=config.DATA_DIR/'training.lock'


def _version():
    try:
        return (Path(__file__).resolve().parent.parent / "VERSION").read_text().strip() or "0.4.1"
    except Exception:
        return "0.4.1"

def active_run(model_name):
    with db.connect() as con:
        return con.execute('SELECT * FROM model_runs WHERE model_name=? AND promoted=1 ORDER BY generation DESC LIMIT 1',(model_name,)).fetchone()

def next_gen(model_name):
    with db.connect() as con:
        row=con.execute('SELECT MAX(generation) g FROM model_runs WHERE model_name=?',(model_name,)).fetchone()
    return int((row['g'] or 0)+1)

def _day_block_split(source_ts,n):
    if n<40: return max(1,n-20),'row-ordered fallback'
    days=[time.strftime('%Y-%m-%d',time.localtime(ts)) for ts in source_ts]
    unique=[]
    for d in days:
        if not unique or unique[-1]!=d: unique.append(d)
    if len(unique)<5:
        return max(1,min(n-20,int(n*.8))),'row-ordered fallback'
    test_days=max(1,int(math.ceil(len(unique)*.20)))
    cutoff_day=unique[-test_days]
    split=next((i for i,d in enumerate(days) if d>=cutoff_day),int(n*.8))
    if split<20 or n-split<20:
        return max(1,min(n-20,int(n*.8))),'row-ordered fallback'
    return split,f'day-blocked chronological holdout ({test_days} whole days)'

def _champion_prediction(old, Xte):
    if old is None or not old['artifact_path'] or old['backend'] != SklearnHistGBBackend.name:
        return None, 'incumbent artifact missing'
    try:
        old_features = json.loads(old['features_json'] or '[]')
    except (TypeError, ValueError):
        return None, 'invalid incumbent feature contract'
    version = old['feature_version']
    if version == FEATURE_VERSION and old_features == list(V3_FEATURES):
        vector = Xte
    elif (version == 'v3-context-1' and isinstance(old_features, list)
          and old_features and all(isinstance(name, str) and name in V3_FEATURES for name in old_features)
          and len(set(old_features)) == len(old_features)):
        # Replay the incumbent's deployed serving projection by name. Legacy
        # comparisons are reported for manual review only.
        vector = Xte[:, [V3_FEATURES.index(name) for name in old_features]]
    else:
        return None, 'incompatible feature contract or version'
    try:
        loaded = SklearnHistGBBackend.load(old['artifact_path'])
        if getattr(loaded.model, 'n_features_in_', None) != vector.shape[1]:
            return None, 'incumbent artifact width mismatch'
        predicted = loaded.predict(vector)
        if np.asarray(predicted).shape != (len(vector),) or not np.all(np.isfinite(predicted)):
            return None, 'nonfinite incumbent holdout predictions'
        return predicted, 'paired incumbent serving-contract holdout'
    except Exception as exc:
        return None, f'incumbent could not be evaluated ({type(exc).__name__})'


def _paired_champion_mae(old, Xte, yte):
    predicted, reason = _champion_prediction(old, Xte)
    return (None if predicted is None else error_stats(yte, predicted)['mae']), reason


def _live_report(model_name, old, spec, now):
    if old is None:
        return None
    # Score only predictions issued after the incumbent's recorded fit. Reuse
    # the audit outcome rather than treating conditional interruptions as errors.
    report = {'generation': old['generation'], 'recent': None, 'preceding': None}
    with db.connect() as con:
        rows = con.execute(f"""SELECT a.predicted_at>=? AS recent, count(*),
                 count(DISTINCT CAST(a.predicted_at / 86400 AS INTEGER)),
                 avg(a.predicted_value - a.actual_value), avg(abs(a.predicted_value - a.actual_value)),
                 avg(abs(t.{spec['target']} - a.actual_value))
            FROM prediction_audit AS a JOIN telemetry AS t ON t.id=a.source_telemetry_id
            WHERE a.model_name=? AND a.generation=? AND a.status='resolved'
              AND a.actual_value IS NOT NULL AND a.predicted_at>=? AND t.source='tessie_api'
            GROUP BY recent""",
            (now - 7 * 86400, model_name, old['generation'],
             max(now - 14 * 86400, old['trained_at']))).fetchall()
    for recent, count, days, bias, mae, persistence in rows:
        report['recent' if recent else 'preceding'] = {
            'rows': count, 'utc_days': days, 'bias': bias, 'mae': mae, 'persistence_mae': persistence,
        }
    recent, prior = report['recent'], report['preceding']
    report['review_degradation'] = bool(
        recent and prior and min(recent['rows'], prior['rows']) >= 40
        and min(recent['utc_days'], prior['utc_days']) >= 3
        and recent['mae'] >= prior['mae'] * 1.25
        and recent['persistence_mae'] is not None and recent['mae'] > recent['persistence_mae'])
    return report


def _specialist_evidence_ok(model_name, source_ts, split, strategy, train_count):
    if model_name not in {'park_soc_180m', 'precondition_pack_30m'}:
        return True, 'general model: original evidence gate'
    # Overlapping samples of one parked event are NOT independent days.
    train_days = len({time.strftime('%Y-%m-%d', time.localtime(t)) for t in source_ts[:split]})
    test_days = len({time.strftime('%Y-%m-%d', time.localtime(t)) for t in source_ts[split:]})
    good = (strategy.startswith('day-blocked') and train_days >= 3 and
            test_days >= 2 and train_count >= 40 and len(source_ts)-split >= 20)
    return bool(good), f'specialist evidence train_days={train_days} test_days={test_days} day_blocked={strategy.startswith("day-blocked")}'


def train_one(model_name: str):
    config.DATA_DIR.mkdir(parents=True, exist_ok=True)
    lock_path = config.DATA_DIR / f'training-{model_name}.lock'
    with lock_path.open('a') as lock:
        try:
            fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except BlockingIOError:
            return {'model': model_name, 'status': 'busy'}
        return _train_one(model_name)


def _qualified_fallback(model_name, active):
    if active is None:
        return None
    record = db.get_state(f'model_activation:{model_name}', {}) or {}
    if record.get('active') != active['generation'] or not record.get('fallback_qualified'):
        return None
    with db.connect() as con:
        return con.execute('SELECT * FROM model_runs WHERE model_name=? AND generation=?',
                           (model_name, record['fallback'])).fetchone()


def _restore_qualified_fallback(model_name, active):
    """Recover from a broken active artifact with recorded qualification evidence."""
    fallback = _qualified_fallback(model_name, active)
    if fallback is None:
        return active, None
    probe = np.zeros((1, len(V3_FEATURES)), dtype=float)
    if _champion_prediction(active, probe)[0] is not None or _champion_prediction(fallback, probe)[0] is None:
        return active, None
    return _apply_rollback(model_name,active,fallback,'active artifact invalid')


def _apply_rollback(model_name, active, fallback, reason):
    key = f'model_activation:{model_name}'
    now = time.time()
    with db.connect() as con:
        con.execute('BEGIN IMMEDIATE')
        if con.execute('UPDATE model_runs SET promoted=0 WHERE model_name=? AND generation=? AND promoted=1',
                       (model_name, active['generation'])).rowcount != 1:
            return active, None
        if con.execute('UPDATE model_runs SET promoted=1 WHERE model_name=? AND generation=?',
                       (model_name, fallback['generation'])).rowcount != 1:
            con.rollback()
            return active, None
        state = {"active":fallback['generation'], "rolled_back":active['generation'],
                 "rolled_back_at":now, "reason":reason}
        _write_state(con, key, state, now)
    return fallback, state


def _write_state(con, key, payload, now):
    con.execute("""INSERT INTO system_state(key,value,updated_at) VALUES(?,?,?)
                   ON CONFLICT(key) DO UPDATE SET value=excluded.value,updated_at=excluded.updated_at""",
                (key, json.dumps(payload), now))


def _train_one(model_name):
    spec = MODEL_SPECS[model_name]
    X, y, source_ids, source_ts, evidence = build_dataset(model_name, evaluation_evidence=True)
    n = len(y)
    need = max(int(spec.get('min_rows', config.MIN_TRAIN_ROWS)), 40)
    key = f'model_evaluation:{model_name}'
    previous = db.get_state(key, {}) or {}
    now = time.time()
    old, rollback = _restore_qualified_fallback(model_name, active_run(model_name))
    live = _live_report(model_name, old, spec, now)
    progress = {key: previous[key] for key in ('last_trained_at', 'trained_fingerprint',
                'last_promoted_at', 'skipped_training_at', 'generation') if key in previous}
    progress.update(model=model_name, evaluated_at=now, recent_live=live)
    if rollback:
        progress['rollback'] = rollback
    if n < need:
        progress.update(status='waiting', reason='insufficient labeled data', rows=n, need=need)
        db.set_state(key, progress)
        return progress
    split, strategy = _day_block_split(source_ts, n)
    train_end = purged_train_end(evidence, source_ts, split)
    evidence_ok, evidence_note = _specialist_evidence_ok(
        model_name, source_ts, split, strategy, train_end)
    if train_end < 40 or n - split < 20 or not evidence_ok:
        progress.update(status='waiting_for_clean_validation', reason=evidence_note,
                        rows=n, train_rows=train_end, test_rows=n-split, validation=strategy)
        db.set_state(key, progress)
        return progress

    X = np.asarray(X, dtype=float)
    y = np.asarray(y, dtype=float)
    eligible = independent_rows(old, source_ts, evidence, split, spec['horizon'])
    support = coverage(eligible, source_ts, evidence)
    eligible_days = support["days"]
    progress.update(validation=strategy, independent_rows=len(eligible),
                    independent_days=eligible_days, independent_sessions=support["sessions"])
    spec_baselines = baseline_predictions(X[eligible], spec, X[:train_end], y[:train_end])
    compare_mae = None
    compare_note = 'no incumbent' if old is None else 'no independent incumbent evidence'
    incumbent = incumbent_stats = None
    if eligible and old is not None:
        incumbent, compare_note = _champion_prediction(old, X[eligible])
        if incumbent is not None:
            incumbent_stats = error_stats(y[eligible], incumbent)
            compare_mae = incumbent_stats['mae']
    baseline_stats = {name: error_stats(y[eligible], pred)
                      for name, pred in spec_baselines.items()} if eligible else {}
    outside = V3_FEATURES.index('outside_temp_c')
    train_temperature = X[:train_end, outside]
    live_temperature = X[eligible, outside]
    train_temperature = train_temperature[np.isfinite(train_temperature)]
    live_temperature = live_temperature[np.isfinite(live_temperature)]
    seasonal_drift = (float(np.median(live_temperature) - np.median(train_temperature))
                      if min(len(train_temperature), len(live_temperature)) >= 40 else None)
    progress.update(incumbent=incumbent_stats, incumbent_comparison=compare_note,
                    baselines=baseline_stats, live_minus_training_median_outside_c=seasonal_drift)
    estimator = SklearnHistGBBackend()
    fingerprint = dataset_fingerprint(X, y, source_ids, source_ts, evidence, train_end, split,
                                      estimator.model.get_params())
    marker = 'dataset_sha256=' + fingerprint
    with db.connect() as con:
        prior = con.execute('SELECT * FROM model_runs WHERE model_name=? ORDER BY generation DESC LIMIT 1',
                            (model_name,)).fetchone()
    model = None
    if prior and (prior['notes'] or '').endswith('; ' + marker):
        try:
            model = SklearnHistGBBackend.load(prior['artifact_path'])
            if model.model.n_features_in_ != X.shape[1]:
                model = None
        except Exception:
            pass
    reused = model is not None
    Xtr, Xte, ytr, yte = X[:train_end], X[split:], y[:train_end], y[split:]
    if not reused:
        model = estimator.fit(Xtr, ytr)
    pred = model.predict(Xte)
    mae = float(mean_absolute_error(yte, pred))
    rmse = float(math.sqrt(mean_squared_error(yte, pred)))
    r2 = float(r2_score(yte, pred)) if len(yte) > 1 else float('nan')
    candidate = pred[np.asarray(eligible, dtype=int) - split]
    candidate_stats = error_stats(y[eligible], candidate) if eligible else None
    context_stats = {}
    eligible_array = np.asarray(eligible, dtype=int)
    for row_index, source_index in enumerate(eligible):
        temperature = X[source_index, V3_FEATURES.index('outside_temp_c')]
        band = ('unknown_temp' if not np.isfinite(temperature) else 'below_20f' if temperature < -6.67
                else '20_to_32f' if temperature < 0 else 'above_freezing')
        group = f'{evidence[source_index][2]}:{band}'
        context_stats.setdefault(group, []).append(row_index)
    for group, indexes in context_stats.items():
        truth = y[eligible_array[indexes]]
        context_stats[group] = {
            'candidate': error_stats(truth, candidate[indexes]),
            'incumbent': error_stats(truth, incumbent[indexes]) if incumbent is not None else None,
            'baselines': {name: error_stats(truth, values[indexes])
                          for name, values in spec_baselines.items()},
        }
    by_regime = {}
    for i, source_index in enumerate(eligible):
        by_regime.setdefault(evidence[source_index][2], []).append(i)
    guards = [(indexes, coverage([eligible[i] for i in indexes], source_ts, evidence))
              for indexes in by_regime.values()]
    recent_regimes = Counter(item[2] for item in evidence[split:] if item[1])
    expected = {name for name, count in recent_regimes.items()
                if count >= max(20, sum(recent_regimes.values()) * .02)}
    independent_ok = (support['windows'] >= 20 and support['days'] >= 7 and support['sessions'] >= 10
                      and strategy.startswith('day-blocked') and expected.issubset(by_regime))
    margin = 1.0 - config.PROMOTE_IMPROVEMENT
    if (independent_ok and not rollback and incumbent is not None and live
            and live['review_degradation']):
        fallback = _qualified_fallback(model_name, old)
        prior_prediction, _ = _champion_prediction(fallback, X[eligible])
        if prior_prediction is not None and genuine_improvement(
                y[eligible],prior_prediction,incumbent,spec_baselines,guards,margin):
            _, rollback = _apply_rollback(model_name, old, fallback,
                                          'qualified fallback outperformed degraded active model')
            if rollback:
                progress['rollback'] = rollback
    promote = bool(config.AUTO_PROMOTE and not rollback and independent_ok and math.isfinite(mae)
                   and (old is None or (old['feature_version'] == FEATURE_VERSION and incumbent is not None))
                   and genuine_improvement(y[eligible], candidate, incumbent, spec_baselines, guards, margin))
    progress.update(candidate=candidate_stats, evidence_by_context=context_stats,
                    regime_coverage=dict(zip(by_regime, (item[1] for item in guards))),
                    missing_regimes=sorted(expected - by_regime.keys()))
    if reused:
        progress.update(status='skipped_training', reason='unchanged labeled dataset',
                        generation=prior['generation'], last_trained_at=prior['trained_at'],
                        skipped_training_at=time.time())
        db.set_state(key, progress)
        return progress
    gen = next_gen(model_name)
    outdir = config.MODEL_DIR / model_name
    outdir.mkdir(parents=True, exist_ok=True)
    artifact = outdir / f'gen-{gen:04d}.joblib'
    if artifact.exists():
        # A failed prior registration can leave a valid, unregistered artifact.
        artifact = outdir / f'gen-{gen:04d}-{time.time_ns()}.joblib'
    temporary = artifact.with_suffix('.pending')
    try:
        model.save(temporary)
        os.replace(temporary, artifact)
    finally:
        temporary.unlink(missing_ok=True)
    notes = ('causal origins with actual target purge; ' + evidence_note + '; ' + compare_note
             + f'; independent_rows={len(eligible)} independent_days={eligible_days}'
             + (f'; incumbent_mae={compare_mae:.6f}' if compare_mae is not None else '') + '; ' + marker)
    trained_at = time.time()
    with db.connect() as con:
        con.execute('BEGIN IMMEDIATE')
        active = con.execute('SELECT generation FROM model_runs WHERE model_name=? AND promoted=1',
                             (model_name,)).fetchall()
        if promote and [row[0] for row in active] != ([] if old is None else [old['generation']]):
            promote = False
        if promote:
            con.execute('UPDATE model_runs SET promoted=0 WHERE model_name=?', (model_name,))
            qualified = (incumbent_stats is not None
                         and incumbent_stats['mae'] <= baseline_stats['persistence']['mae'])
            _write_state(con, f'model_activation:{model_name}',
                         {'active':gen, 'fallback':old['generation'] if old else None,
                          'fallback_qualified':qualified, 'promoted_at':trained_at}, trained_at)
        con.execute('''INSERT INTO model_runs(model_name,backend,generation,trained_at,rows_total,rows_train,rows_test,mae,rmse,r2,promoted,artifact_path,features_json,target,horizon_minutes,notes,validation_strategy,test_start_ts,test_end_ts,regime,feature_version)
                       VALUES(?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)''',
                    (model_name, model.name, gen, trained_at, n, len(ytr), len(yte),
                     mae, rmse, r2, int(promote), str(artifact), json.dumps(V3_FEATURES),
                     spec['target'], spec['horizon'], notes, strategy,
                     float(source_ts[split]) if split < len(source_ts) else None,
                     float(source_ts[-1]) if source_ts else None, spec.get('regime'), FEATURE_VERSION))
    reason = 'new or changed labeled evidence'
    if live and live['review_degradation']:
        reason = 'new evidence with recent incumbent degradation'
    elif seasonal_drift is not None and abs(seasonal_drift) >= 5:
        reason = 'new evidence with seasonal temperature shift'
    progress.update(status='trained', reason=reason,
                    last_trained_at=trained_at, trained_fingerprint=fingerprint,
                    generation=gen, rows=n, train_rows=len(ytr), test_rows=len(yte),
                    mae=mae, rmse=rmse, r2=r2, promoted=promote, regime=spec.get('regime'),
                    comparison_baseline_mae=compare_mae, promotion_reason=compare_note,
                    evidence=evidence_note)
    if promote:
        progress['last_promoted_at'] = trained_at
    db.set_state(key, progress)
    return progress

def train_all():
    db.init_db(); results=[]; config.DATA_DIR.mkdir(parents=True,exist_ok=True)
    if LOCK.exists() and time.time()-LOCK.stat().st_mtime<7200: return [{'status':'busy'}]
    LOCK.write_text(str(os.getpid())); db.set_state('training',{'status':'running','started_at':time.time(),'version':_version()})
    try:
        from .event_engine import rebuild_events
        try: event_result=rebuild_events(config.EVENT_LOOKBACK_DAYS)
        except Exception as e: event_result={'status':'error','error':f'{type(e).__name__}: {e}'}
        for name in MODEL_SPECS:
            try: results.append(train_one(name))
            except Exception as e: results.append({'model':name,'status':'error','error':f'{type(e).__name__}: {e}'})
        trip_models=[]
        try:
            from .event_models import train_all as train_trip_models
            trip_models=train_trip_models()
        except Exception as e:
            trip_models=[{'status':'error','error':f'{type(e).__name__}: {e}'}]
        neural=[]
        if config.NEURAL_CHALLENGER:
            try:
                from .neural_challenger import train_challengers
                neural=train_challengers()
            except Exception as e:
                neural=[{'status':'error','error':f'{type(e).__name__}: {e}'}]
        state={'status':'idle','finished_at':time.time(),'results':results,'event_refresh':event_result,'trip_models':trip_models,'neural_challengers':neural,'version':_version()}
        db.set_state('training',state)
        try:
            from .readiness import snapshot_readiness
            state['readiness_snapshot']=snapshot_readiness()
            db.set_state('training',state)
        except Exception: pass
        return results+([{'trip_models':trip_models}] if trip_models else [])+([{'neural_challengers':neural}] if neural else [])
    finally:
        try: LOCK.unlink()
        except FileNotFoundError: pass

if __name__=='__main__':
    p=argparse.ArgumentParser(); p.add_argument('--model',choices=list(MODEL_SPECS)+['all'],default='all'); a=p.parse_args()
    print(json.dumps(train_all() if a.model=='all' else [train_one(a.model)],indent=2))
