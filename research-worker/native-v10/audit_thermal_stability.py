"""Measure how fixed-horizon development rankings depend on individual days."""
from collections import defaultdict
from contextlib import closing
import json
from pathlib import Path
import sqlite3
import statistics
import sys

from audit_thermal_intervals import predictor
import thermal_fit


def audit(db):
    query = """
        SELECT f.id,a.manifest,f.result FROM archive_fit_receipts f
        JOIN archive_replays a ON a.id=f.dataset ORDER BY a.scope,a.label,f.id
    """
    for identity, source, result in db.execute(query):
        item, receipt = json.loads(source), json.loads(result)
        if receipt.get('policy') != thermal_fit.POLICY:
            continue
        train, calibration, evaluation = thermal_fit.partitions(item)
        methods = sorted(receipt['metrics'])
        predictions = {
            method: predictor(item, {**receipt, 'selected_on_calibration': method}, train)
            for method in methods
        }

        def losses(rows):
            daily = defaultdict(lambda: defaultdict(list))
            for row in rows:
                for name, predict in predictions.items():
                    daily[int(row[0]//thermal_fit.DAY)][name].append(abs(row[-1]-predict(row)))
            return [{name: statistics.mean(values) for name, values in day.items()}
                    for day in daily.values()]

        selection, test = losses(calibration), losses(evaluation)
        chosen = receipt['selected_on_calibration']

        def mean(days, method):
            return statistics.mean(day[method] for day in days)

        if min(methods, key=lambda method: (mean(selection, method), method)) != chosen:
            raise ValueError(f'Archived ranking mismatch for {identity}')
        winners = defaultdict(int)
        for i in range(len(selection)):
            remainder = selection[:i] + selection[i+1:]
            winner = min(methods, key=lambda method: (mean(remainder, method), method))
            winners[winner] += 1
        paired = [day[chosen]-day['persistence'] for day in test]
        leave_one_out = [statistics.mean(paired[:i]+paired[i+1:]) for i in range(len(paired))]
        yield {
            'receipt': identity, 'scope': item['scope'], 'horizon': item['label'],
            'calibration_days': len(selection), 'evaluation_days': len(test),
            'selected': chosen, 'selection_without_one_day': dict(winners),
            'evaluation_delta_vs_persistence_f': statistics.mean(paired),
            'evaluation_delta_leave_one_day_out_range_f': [min(leave_one_out), max(leave_one_out)],
            'wins_ties_losses_by_evaluation_day': [
                sum(delta < 0 for delta in paired), sum(delta == 0 for delta in paired),
                sum(delta > 0 for delta in paired),
            ],
        }


if __name__ == '__main__':
    uri = Path(sys.argv[1]).resolve().as_uri() + '?mode=ro'
    with closing(sqlite3.connect(uri, uri=True)) as db:
        print(json.dumps({'classification':'retrospective sensitivity diagnostic',
                          'new_independent_observations':0,
                          'cohorts':list(audit(db))}, indent=2, allow_nan=False))
