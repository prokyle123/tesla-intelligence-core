"""Compare a desktop-local GPU trace with its committed research checkpoints."""
import argparse
from contextlib import closing
import csv
from datetime import datetime
import json
from pathlib import Path
import sqlite3
import statistics


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('trace', type=Path)
    parser.add_argument('ledger', type=Path)
    args = parser.parse_args()
    with args.trace.open() as stream:
        samples = [
            (datetime.strptime(stamp.strip(), '%Y/%m/%d %H:%M:%S.%f').timestamp(), float(util))
            for stamp, util, *_ in csv.reader(stream)
        ]
    first, last = samples[0][0], samples[-1][0]
    with closing(sqlite3.connect(args.ledger.resolve().as_uri()+'?mode=ro', uri=True)) as db:
        checkpoints = db.execute("""
            SELECT b.at,b.seconds,j.kind,b.job,json_extract(b.data,'$.execution.kernel_seconds')
            FROM batches b JOIN jobs j ON j.id=b.job
            WHERE b.at<=? AND b.at+b.seconds>=?
            AND json_extract(b.data,'$.execution.kernel_seconds')>0 ORDER BY b.at
        """, (last, first)).fetchall()
    # A sample near a checkpoint can include other activity. Retain a generous
    # two-second margin for the polling cadence and GPU metric sampling window.
    margin = 2.
    overlap = [
        utilization for at,utilization in samples
        if any(start-margin <= at <= start+duration+margin
               for start,duration,*_ in checkpoints)
    ]
    result = {
        'trace_start_epoch': first,
        'duration_seconds': last-first,
        'samples': len(samples),
        'committed_cuda_checkpoints': len(checkpoints),
        'unique_checkpoint_jobs': len({row[3] for row in checkpoints}),
        'checkpoint_wall_seconds': sum(row[1] for row in checkpoints),
        'reported_kernel_seconds': sum(row[4] for row in checkpoints),
        'samples_near_committed_checkpoints': len(overlap),
        'mean_utilization_near_checkpoints_pct': statistics.mean(overlap) if overlap else None,
        'samples_at_least_80_pct_near_checkpoints': sum(value >= 80 for value in overlap),
        'all_samples_at_least_80_pct': sum(value >= 80 for _, value in samples),
        'scope': 'Temporal proximity to committed research checkpoints. Live forecasts, '
                 'uncommitted work and unrelated GPU processes are outside the ledger comparison.',
    }
    print(json.dumps(result, indent=2, allow_nan=False))


if __name__ == '__main__':
    main()
