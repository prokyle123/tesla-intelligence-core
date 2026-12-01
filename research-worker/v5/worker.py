"""Bounded CPU-only research protocol for verified passive thermal forecasts."""
import hashlib
import json
import math
import os
import statistics
import sys

VERSION = 'thermal-residual-2'
LIMIT = 1_000_000
DAY = 86400
OBSERVATION_MARGIN = 1200
MASKS = ('bias', 'ambient', 'forecast', 'combined')


def canonical(value):
    return json.dumps(value, sort_keys=True, separators=(',', ':'), allow_nan=False).encode()


def digest(value):
    return hashlib.sha256(canonical(value)).hexdigest()


def read_message(stream):
    raw = stream.read(LIMIT + 1)
    if len(raw) > LIMIT:
        raise ValueError('message exceeds protocol limit')
    return json.loads(raw)


def validate(job):
    if job['version'] != VERSION or job['method'] not in MASKS:
        raise ValueError('unsupported research job')
    rows = job['rows']
    if not 12 <= len(rows) <= 1000:
        raise ValueError('unsupported dataset size')
    previous_end = 0
    for issued, end, scored, prediction, ambient, actual in rows:
        if not all(type(x) in (int, float) and math.isfinite(x)
                   for x in (issued, end, scored, prediction, ambient, actual)):
            raise ValueError('invalid observation')
        if not previous_end + OBSERVATION_MARGIN < issued < end <= scored or not all(
                -100 <= value <= 200 for value in (prediction, ambient, actual)):
            raise ValueError('invalid chronology or temperature')
        previous_end = end
    if len(list(folds(rows))) < 3:
        raise ValueError('insufficient independent validation days')


def features(row, method):
    forecast = (row[3] - 50) / 30 if method in ('forecast', 'combined') else 0
    ambient = (row[4] - 50) / 30 if method in ('ambient', 'combined') else 0
    return (1, forecast, ambient)


def folds(rows):
    for day in sorted({int(row[0] // DAY) for row in rows}):
        test = [row for row in rows if int(row[0] // DAY) == day]
        train = [row for row in rows if row[2] < day * DAY]
        if len(train) >= 8 and len({int(row[0] // DAY) for row in train}) >= 5:
            yield day, train, test


def fit(rows, method):
    samples = [(features(row, method), row[5] - row[3]) for row in rows]
    coefficients = [0.0] * 3
    for _ in range(32):
        for i in range(3):
            numerator = sum(x[i] * (y - sum(x[j] * coefficients[j]
                            for j in range(3) if j != i)) for x, y in samples)
            denominator = sum(x[i] ** 2 for x, _ in samples) + (2 if i else 1)
            coefficients[i] = max(-15, min(15, numerator / denominator))
    return coefficients


def metrics(errors):
    return {
        'mae': statistics.mean(abs(error) for error in errors),
        'rmse': math.sqrt(statistics.mean(error**2 for error in errors)),
        'bias': statistics.mean(errors),
    }


def score(job, result):
    data = job['rows']
    partitions = list(folds(data))
    if set(result) != {'job', 'folds'} or result['job'] != digest(job):
        raise ValueError('result does not match job')
    if len(result['folds']) != len(partitions):
        raise ValueError('unexpected fold count')
    daily = []
    for (day, _, test), (result_day, coefficients) in zip(partitions, result['folds']):
        if result_day != day or len(coefficients) != 3 or not all(
                type(x) in (int, float) and -15 <= x <= 15 for x in coefficients):
            raise ValueError('invalid fold coefficients')
        baseline = [row[3] - row[5] for row in test]
        residual = [error + max(-15, min(15, sum(a*b for a, b in
                    zip(coefficients, features(row, job['method'])))))
                    for row, error in zip(test, baseline)]
        daily.append((metrics(baseline), metrics(residual)))
    return {
        'days': len(daily),
        'windows': sum(len(test) for _, _, test in partitions),
        **{name: {key: statistics.mean(pair[i][key] for pair in daily)
                  for key in ('mae', 'rmse', 'bias')}
           for i, name in enumerate(('baseline', 'challenger'))},
    }


def execute(job):
    validate(job)
    return {'job': digest(job), 'folds': [
        [day, fit(train, job['method'])] for day, train, _ in folds(job['rows'])
    ]}


def main():
    request = read_message(sys.stdin.buffer)
    import advanced
    import numeric

    if request == {'operation': 'capabilities'}:
        response = {'version': VERSION, 'cpu_only': True, 'methods': list(MASKS),
                    'accepting': os.getloadavg()[0] < 1.5 * (os.cpu_count() or 1),
                    'advanced': advanced.VERSION, 'advanced_configs': list(advanced.CONFIGS)}
        if numeric.available():
            limits=numeric.admission()
            response.update(numeric=numeric.VERSION,numeric_configs=list(numeric.CONFIGS),
                            numeric_resources=limits)
    elif set(request) == {'operation', 'job'} and request['operation'] == 'replay':
        response = execute(request['job'])
    elif request == {'operation': 'inventory'}:
        response = advanced.inventory()
    elif set(request) == {'operation','job'} and request['operation'] == 'replay-advanced':
        response = advanced.execute(request['job'], parallel=True)
    elif set(request) == {'operation','job'} and request['operation'] == 'replay-numeric':
        job=request['job']
        numeric.validate(job)
        allowance=numeric.admission()['parallel_limit']
        if not numeric.available() or allowance<1:
            raise ValueError('desktop numerical admission declined')
        sys.stdout.buffer.write(canonical({'event':'accepted','job':digest(job)})+b'\n')
        sys.stdout.buffer.flush()
        response = numeric.execute(job,allowance=allowance)
    else:
        raise ValueError('unsupported operation')
    sys.stdout.buffer.write(canonical(response) + b'\n')


if __name__ == '__main__':
    main()
