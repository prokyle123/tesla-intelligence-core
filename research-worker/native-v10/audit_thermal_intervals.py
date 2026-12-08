"""Audit calibration grain on Pi-verified fixed-horizon thermal grid receipts."""
import argparse
from collections import defaultdict
from contextlib import closing
import json
import math
from pathlib import Path
import sqlite3
import statistics

import archive
import thermal_fit


def predictor(item, report, train):
    method = report['selected_on_calibration']
    label = item['label']
    charging = item['scope'] == 'level1'
    if method == 'persistence':
        return lambda row: row[2]
    if method == 'bias_correction':
        bias = statistics.median(row[-1] - row[2] for row in train)
        return lambda row: row[2] + bias
    if method == 'archive_physical_residual':
        horizon = archive.HORIZONS[label]
        fit = archive.fit(train, charging, horizon=horizon)
        return lambda row: (
            archive.predict(row, fit['rate'], fit['heat'], horizon=horizon) + fit['residual']
        )
    candidate = thermal_fit.proposal(report['finalists'][method], charging)
    return lambda row: thermal_fit.cpu_prediction(row, candidate, label)


def day_errors(rows, predict):
    days = defaultdict(list)
    for row in rows:
        days[int(row[0] // thermal_fit.DAY)].append(abs(row[-1] - predict(row)))
    return days


def conformal_radius(errors, alpha):
    errors = sorted(errors)
    rank = math.ceil((1 - alpha) * (len(errors) + 1))
    return errors[rank - 1] if rank <= len(errors) else None


def score(days, radius, alpha):
    if radius is None:
        return None
    # Give each evaluation day equal weight regardless of the number of issue windows.
    return {
        'width_f': 2 * radius,
        'mean_within_day_coverage': statistics.mean(
            statistics.mean(e <= radius for e in errors) for errors in days.values()),
        'all_windows_covered_days': sum(max(errors) <= radius for errors in days.values()),
        'interval_score_f': statistics.mean(
            statistics.mean(2 * radius + 2 * max(0, e - radius) / alpha for e in errors)
            for errors in days.values()),
    }


def audit(db):
    rows = db.execute("""
        SELECT fits.id, archive.manifest, fits.result
        FROM archive_fit_receipts fits JOIN archive_replays archive ON archive.id=fits.dataset
        ORDER BY archive.scope, archive.label, fits.id
    """)
    for identity, manifest, report in rows:
        report = json.loads(report)
        if report.get('policy') != thermal_fit.POLICY or report.get('decision') != 'SHADOW_ONLY':
            continue
        item = json.loads(manifest)
        train, calibration, test = thermal_fit.partitions(item)
        predict = predictor(item, report, train)
        cal, outcomes = day_errors(calibration, predict), day_errors(test, predict)
        method = report['selected_on_calibration']
        archived_radius = report['metrics'][method]['width_f']
        window_radius = conformal_radius((e for values in cal.values() for e in values), .1)
        if archived_radius != window_radius:
            raise ValueError(f'Window calibration receipt mismatch for {identity}')
        yield {
            'receipt': identity, 'scope': item['scope'], 'horizon': item['label'],
            'selected_on_calibration': method, 'calibration_days': len(cal),
            'evaluation_days': len(outcomes),
            'calibration_windows': sum(map(len, cal.values())),
            'evaluation_windows': sum(map(len, outcomes.values())),
            'archived_window_policy': score(outcomes, window_radius, .1),
            'day_max_diagnostic': score(outcomes, conformal_radius(map(max, cal.values()), .1), .1),
        }


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('ledger', type=Path)
    args = parser.parse_args()
    with closing(sqlite3.connect(args.ledger.resolve().as_uri() + '?mode=ro', uri=True)) as db:
        output = list(audit(db))
    print(json.dumps({
        'classification': 'retrospective development diagnostic',
        'qualification_evidence_added': 0,
        'nominal_coverage': .9,
        'limitations': ('Previously examined data. Model selection and calibration share days. '
                        'Day maxima target simultaneous within-day coverage. Day exchangeability '
                        'is unverified. Null means no finite radius at the requested level.'),
        'cohorts': output,
    }, indent=2, allow_nan=False))


if __name__ == '__main__':
    main()
