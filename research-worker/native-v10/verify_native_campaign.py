"""Verify finished native folds against the sealed archive on the Pi CPU."""
import argparse
import hashlib
import json
from pathlib import Path
import statistics
import time

from native_campaign import TOTAL, cpu_objective, make_data, partition, replay, utc_day
import native_profiles as profiles


def median(values):
    observed=[value for value in values if value is not None]
    return statistics.median(observed) if observed else None


def verify(archive, snapshot):
    raw = archive.read_bytes()
    digest = hashlib.sha256(raw).hexdigest()
    payload = json.loads(snapshot.read_text(encoding='utf-8'))['desktop']['native_research']
    fit, calibration, evaluation = partition(json.loads(raw)['visits'])
    fit_days = {utc_day(visit) for visit in fit}
    verified = []
    for campaign in payload['campaigns']:
        if campaign['state'] != 'completed':
            continue
        report = campaign['result']
        cfg = campaign['config']
        day, family = cfg.get('withheld_day'), cfg['family']
        adaptive = cfg.get('policy')==profiles.POLICY
        budget = cfg['budget'] if adaptive else TOTAL
        if (campaign['dataset'] != digest or (not adaptive and day not in fit_days) or
                family not in ('single', 'dual') or campaign['done'] != budget or
                report['decision'] != 'DEVELOPMENT_ONLY'):
            raise ValueError('Native receipt does not match the frozen campaign')
        training = [visit for visit in fit if utc_day(visit) != day]
        dual = family == 'dual'
        matrix = profiles.matrix(training,cfg,make_data) if adaptive else make_data(training)
        if adaptive:
            if profiles.identity(digest,cfg)!=campaign['id'] or report['evaluations']!=budget:
                raise ValueError('Adaptive receipt identity or budget differs')
            indexed=profiles.parameters(cfg,report['winner_index'],1)[0]
            if any(abs(a-b)>1e-12 for a,b in zip(indexed,report['parameters'],strict=True)):
                raise ValueError('Adaptive winner parameters differ from its indexed candidate')
        mae, objective = cpu_objective(matrix, report['parameters'], dual)
        discrepancy = max(abs(mae-report['training_mae_f']), abs(objective-report['objective_f']))
        if adaptive and cfg['stage']=='profile':
            minima=report['profile_minima']
            if profiles.profile_stats(minima,cfg['axis']) != report['profile']:
                raise ValueError('Profile summary differs from the reported extrema')
            for slot in range(profiles.BINS):
                best, recorded_mae, index, params=minima[str(slot)]
                if index%profiles.BINS!=slot:
                    raise ValueError('Candidate belongs to a different profile bin')
                expected=profiles.parameters(cfg,index,1)[0]
                if any(abs(a-b)>1e-12 for a,b in zip(expected,params)):
                    raise ValueError('Profile candidate differs from its indexed parameters')
                independent_mae,independent_loss=cpu_objective(matrix,expected,dual)
                discrepancy=max(discrepancy,abs(best-independent_loss),abs(recorded_mae-independent_mae))
        if discrepancy > 1e-8:
            raise ValueError(f'Native winning objective differs by {discrepancy} F')
        development = replay(calibration, evaluation, report['parameters'], dual)
        horizon_metrics = {}
        for horizon, metrics in development.items():
            old = report['development'][horizon]
            pairs=[(old[group][key],metrics[group][key])
                   for group in ('candidate','persistence') for key in metrics[group]]
            fields=('development_days','development_visits','calibration_days',
                    'interval_radius_f','observed_interval_coverage')
            pairs.extend((old[key],metrics[key]) for key in fields)
            for saved,recomputed in pairs:
                if (saved is None) != (recomputed is None):
                    raise ValueError('Development replay changed interval support')
                if saved is not None:
                    discrepancy=max(discrepancy,abs(saved-recomputed))
            if discrepancy > 1e-8:
                raise ValueError(f'Development replay differs by {discrepancy} F')
            horizon_metrics[horizon] = {
                'candidate_mae_f': metrics['candidate']['mae_f'],
                'persistence_mae_f': metrics['persistence']['mae_f'],
                'development_days': metrics['development_days'],
                'calibration_days': metrics['calibration_days'],
                'interval_radius_f': metrics['interval_radius_f'],
                'interval_coverage': metrics['observed_interval_coverage'],
                'development_visits': metrics['development_visits'],
                'rmse_f': metrics['candidate']['rmse_f'],
                'bias_f': metrics['candidate']['bias_actual_minus_prediction_f'],
            }
        verified.append({'job':campaign['id'],'family':family,'withheld_day':day,
                         'disagreement_f':discrepancy,'metrics':horizon_metrics,
                         **({'stage':cfg['stage'],'profile':report.get('profile')} if adaptive else {})})
    family_metrics = {}
    for family in ('single','dual'):
        rows = [record['metrics'] for record in verified if record['family']==family and 'stage' not in record]
        if rows:
            family_metrics[family] = {h:{k:median([row[h][k] for row in rows])
                for k in rows[0][h]} for h in rows[0]}
    return {'schema':2,'at':time.time(),'desktop_snapshot_at':payload['at'],'decision':'DEVELOPMENT_ONLY',
            'archive_sha256':digest,'completed_verified':len(verified),'total_folds':len(payload['campaigns']),
            'max_disagreement_f':max((row['disagreement_f'] for row in verified),default=None),
            'method':'Recompute objective and replay on Pi CPU',
            'horizon_medians':family_metrics,'receipts':verified}


if __name__ == '__main__':
    parser=argparse.ArgumentParser(description=__doc__)
    parser.add_argument('archive',type=Path)
    parser.add_argument('snapshot',type=Path)
    parser.add_argument('output',type=Path)
    args=parser.parse_args()
    if args.output.exists():
        current=json.loads(args.output.read_text(encoding='utf-8'))
        snap=json.loads(args.snapshot.read_text(encoding='utf-8'))['desktop']['native_research']
        finished={item['id'] for item in snap['campaigns'] if item['state']=='completed'}
        if current.get('schema')==2 and finished=={item['job'] for item in current['receipts']}:
            raise SystemExit(0)
    result=verify(args.archive,args.snapshot)
    pending=args.output.with_suffix('.next')
    with pending.open('w',encoding='utf-8') as fp:
        json.dump(result,fp,allow_nan=False,separators=(',',':'))
    pending.replace(args.output)
    print(json.dumps({k:v for k,v in result.items() if k!='receipts'},allow_nan=False))
