"""Finite, chronological architecture comparisons for the Pi archive."""
import math
import statistics

if __package__:
    from . import archive
else:
    import archive

POLICY = 'archive-architecture-fixed-horizon-2'
RATE_PAIRS = ((.015, .10), (.03, .15), (.05, .225), (.075, .30))
FAST_SHARES = (.25, .5, .75)
RIDGE_PENALTY = 4
FOLD_START = 8
FOLD_SIZE = 4
CALIBRATION_LEVEL = .9
RESIDUAL_METHODS = ('median_residual', 'gap_ridge', 'ambient_ridge')


def double_response(hours, slow, fast, share):
    slow_change = -math.expm1(-slow*hours)
    fast_change = -math.expm1(-fast*hours)
    return ((1-share)*slow_change+share*fast_change,
            (1-share)*slow_change/slow+share*fast_change/fast)


def double_features(row, slow, fast, share, *, horizon=None):
    change, heat_response = double_response(horizon if horizon is not None else (row[1]-row[0])/3600, slow, fast, share)
    return row[2]+(row[3]-row[2])*change, row[4]*heat_response


def fit_double(rows, charging, *, horizon=None):
    candidates = []
    for slow, fast in RATE_PAIRS:
        for share in FAST_SHARES:
            inputs = [double_features(row, slow, fast, share, horizon=horizon) for row in rows]
            heat = 0
            if charging:
                heat = min(5,max(0,sum(x*(row[-1]-base) for row,(base,x) in zip(rows,inputs))
                                       /sum(x*x for _,x in inputs)))
            loss = statistics.mean(abs(row[-1]-base-heat*x) for row,(base,x) in zip(rows,inputs))
            candidates.append((loss, slow, fast, share, heat))
    _, slow, fast, share, heat = min(candidates)
    return [slow,fast,share,heat]


def ridge(values, errors):
    center = statistics.mean(values)
    scale = statistics.pstdev(values) or 1
    standardized = [(value-center)/scale for value in values]
    bias = statistics.mean(errors)
    slope = sum(x*(y-bias) for x,y in zip(standardized,errors))
    slope /= sum(x*x for x in standardized)+RIDGE_PENALTY
    return [center,scale,bias,slope]


def fit(rows, charging, *, horizon=None):
    thermal = archive.fit(rows,charging,horizon=horizon)
    errors = [row[-1]-archive.predict(row,thermal['rate'],thermal['heat'],horizon=horizon) for row in rows]
    return {'single':thermal, 'double':fit_double(rows,charging,horizon=horizon),
            'gap_ridge':ridge([row[2]-row[3] for row in rows],errors),
            'ambient_ridge':ridge([row[3] for row in rows],errors)}


def predict(row, model, *, horizon=None):
    thermal = model['single']
    physical = archive.predict(row,thermal['rate'],thermal['heat'],horizon=horizon)
    double = model['double']
    base, response = double_features(row,*double[:3],horizon=horizon)
    results = {'persistence':row[2], 'single_rate':physical,
               'two_rate':base+double[3]*response,'median_residual':physical+thermal['residual']}
    for method,value in (('gap_ridge',row[2]-row[3]),('ambient_ridge',row[3])):
        center,scale,bias,slope = model[method]
        # Keep issue-time extrapolation outside training support bounded.
        offset=bias+slope*max(-3,min(3,(value-center)/scale))
        results[method]=physical+offset
    return results


def errors(rows, model, blend=(), *, horizon=None):
    output = {}
    for row in rows:
        points = predict(row,model,horizon=horizon)
        if blend:
            points['walk_selected_ensemble']=statistics.mean(points[name] for name in blend)
        for name,point in points.items():
            output.setdefault(name,[]).append(row[-1]-point)
    return output


def replay(item):
    archive.validate(item)
    rows = item['rows']
    horizon=archive.HORIZONS[item['label']]
    cal_start,test_start = len(rows)//2,3*len(rows)//4
    charging = item['scope']=='level1'
    walk = []
    walk_errors = {}
    for index in range(FOLD_START,cal_start,FOLD_SIZE):
        forward = rows[index:min(cal_start,index+FOLD_SIZE)]
        model = fit(rows[:index],charging,horizon=horizon)
        scored = errors(forward,model,horizon=horizon)
        for name,values in scored.items():
            walk_errors.setdefault(name,[]).extend(values)
        walk.append({'training_visits':index,'test_start':forward[0][0],'model':model,
                     'scores':{name:archive.metrics(values) for name,values in scored.items()}})
    # Architecture weights are decided before calibration and the reused holdout.
    blend = ['persistence','median_residual']
    if len(walk)>=3:
        ranked = sorted((statistics.mean(map(abs,values)),name) for name,values in walk_errors.items())
        blend = [name for _,name in ranked[:2]]

    model = fit(rows[:cal_start],charging,horizon=horizon)
    calibrated = errors(rows[cal_start:test_start],model,blend,horizon=horizon)
    holdout = errors(rows[test_start:],model,blend,horizon=horizon)
    candidates = {}
    for name,values in holdout.items():
        calibration_errors = sorted(map(abs,calibrated[name]))
        rank = math.ceil(CALIBRATION_LEVEL*(len(calibration_errors)+1))
        width = calibration_errors[rank-1] if rank<=len(calibration_errors) else None
        candidates[name] = {**archive.metrics(values,width),'calibration_half_width_f':width}
    return {
        'evidence':'retrospective architecture study on previously analyzed visits','decision':'SHADOW_ONLY',
        'hypothesis':'Two thermal time constants or regularized residuals may lower replay error.',
        'split_visits':[cal_start,test_start-cal_start,len(rows)-test_start],
        'holdout_start':rows[test_start][0],'policy':POLICY,'ensemble':blend,
        'configuration':{'rate_pairs':RATE_PAIRS,'fast_shares':FAST_SHARES,'ridge_penalty':RIDGE_PENALTY,
                         'calibration_level':CALIBRATION_LEVEL},
        'coefficients':model,'walk_forward':walk,'candidates':candidates,
        'residual_fits':len(RESIDUAL_METHODS)*(1+len(walk)),
        'limitations':'The final visits were used in the earlier project replay. Independent prospective scoring is pending.'
    }
