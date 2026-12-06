"""Versioned feature ablation batches on the existing EDGE job and receipt protocol."""
import json
import math
import statistics

from ghost_tesla_ai import telemetry_registry as registry
from ghost_tesla_ai.research_lab import archive, thermal_fit

PROTOCOL='edge-ridge-study-v2'
BASE=('bias','pack_ambient','power','pack','transfer','heat','positive_gradient','negative_gradient')
EXTRA=registry.MODEL_FEATURES
COLS=(*BASE,*EXTRA)
INDEX={name:i for i,name in enumerate(COLS)}
CAMPAIGNS={
    'state-ablation':('soc_centered','module_spread','cabin_gradient'),
    'thermal-history':('pack_slope','ambient_slope','utc_sin','utc_cos'),
    'cold-regime':('soc_centered','module_spread','cabin_gradient'),
    'rolling-origin':('soc_centered','module_spread','cabin_gradient','pack_slope','ambient_slope'),
    'regularization-sensitivity':('soc_centered','module_spread','cabin_gradient'),
    'mild-regime':('soc_centered','module_spread','cabin_gradient'),
    'charging-response':('charge_input','module_spread','soc_centered'),
}
SELECTOR='independent-utc-day-mean-v1'
EXPLORATORY=frozenset(('cold-regime','rolling-origin','charging-response','regularization-sensitivity','mild-regime'))


def families(extra, campaign=None):
    base=[0,1,2,3]
    all_indices=[*base,*(INDEX[k] for k in extra)]
    if campaign == 'regularization-sensitivity':
        return {
            'control': {'indices': base, 'ridge': .20},
            **{f'{name}_{strength}': {'indices': indices, 'ridge': penalty}
               for name, indices in (('original', base), ('expanded', all_indices))
               for strength, penalty in (('light', .05), ('moderate', .1), ('strong', .4), ('very_strong', 1.6))},
        }
    return {
        'control':{'indices':base,'ridge':.20},
        'expanded_ridge':{'indices':all_indices,'ridge':.20},
        'expanded_strong_ridge':{'indices':all_indices,'ridge':.80},
        'physics_expanded':{'indices':[0,1,2,4,5,*all_indices[4:]],'ridge':.20},
        'nonlinear_expanded':{'indices':[0,1,2,6,7,*all_indices[4:]],'ridge':.20},
        **{f'without_{key}':{'indices':[i for i in all_indices if i!=INDEX[key]],'ridge':.20}
           for key in extra}
    }


def plan(db, archives, features, vehicle, now, version, wire_schema, science):
    if not vehicle:
        return 0
    queued=db.execute("SELECT COUNT(*) FROM jobs WHERE kind='study' AND state IN ('queued','leased')").fetchone()[0]
    created=0
    for source in archives.execute('''SELECT id,scope,label,manifest FROM archive_replays a
        WHERE a.id=(SELECT b.id FROM archive_replays b WHERE a.scope=b.scope AND a.label=b.label
        ORDER BY b.last_end DESC,b.id LIMIT 1) AND scope IN ('level1','parked') AND label IN ('h1','h3')
        ORDER BY scope,label'''):
        item=json.loads(source['manifest'])
        archive.validate(item)
        split=thermal_fit.partitions(item)
        if not split:continue
        expanded=None
        for campaign,extra in CAMPAIGNS.items():
            if queued+created>=8:return created
            previous=db.execute('''SELECT max(s.train_end) FROM edge_studies s JOIN jobs j ON j.id=s.id
                WHERE s.scope=? AND s.horizon=? AND json_extract(s.spec,'$.model.campaign')=?
                AND j.state<>'cancelled' ''',(source['scope'],source['label'],campaign)).fetchone()[0]
            if previous is not None and len({int(r[0]//science.DAY) for r in split[0] if r[0]>previous})<science.MIN_NEW_DAYS:
                continue
            if campaign=='charging-response' and source['scope']!='level1':
                continue
            if expanded is None:
                expanded={r[0]:registry.sample_features(features,vehicle,r[0]) for fold in split for r in fold}
            indices=[EXTRA.index(k) for k in extra]
            candidate=split
            if campaign=='rolling-origin':
                # Earlier chronological origin; keep the original late interval untouched.
                days=sorted({int(r[0]//science.DAY) for r in split[0]})
                if len(days)<10:continue
                boundary=days[2*len(days)//3]*science.DAY
                candidate=([r for r in split[0] if r[1]<boundary],
                           [r for r in split[0] if r[0]>=boundary],split[1])
            elif campaign=='cold-regime':
                candidate=tuple([r for r in fold if r[3]<=40] for fold in split)
            elif campaign=='mild-regime':
                candidate=tuple([r for r in fold if r[3]>40] for fold in split)
            cohort=[[r for r in fold if all(expanded[r[0]][i] is not None for i in indices)] for fold in candidate]
            if any(len({int(r[0]//science.DAY) for r in fold})<5 for fold in cohort):
                continue
            train,selection,held=cohort
            train_end=max(r[1] for r in train)
            if previous is not None and len({int(r[0]//science.DAY) for r in train if r[0]>previous})<science.MIN_NEW_DAYS:
                continue
            hours=science.HORIZONS[source['label']]
            physical=archive.fit(train,source['scope']=='level1',horizon=hours)
            def convert(fold):
                records=[]
                for row in fold:
                    base=science.row_features(row,physical,hours,adaptive=True)
                    # Wire vectors use every feature slot but only the declared columns are solvable.
                    # Undeclared columns remain null. They cannot be read by any submitted family.
                    extra_values=[x if i in indices else None for i,x in enumerate(expanded[row[0]])]
                    records.append([base[:8]+extra_values,base[8],base[9],base[10]])
                return records
            train_records,test_records,hold_records=map(convert,cohort)
            data=[[*x,actual-base] for x,base,actual,_day in train_records]
            model={'version':version,'protocol':PROTOCOL,'feature_schema':registry.VERSION,'campaign':campaign,
                   'required':extra,'columns':COLS,'families':families(extra,campaign),'selector':SELECTOR,
                   'purpose':'exploratory' if campaign in EXPLORATORY else 'prospective screening'}
            spec={'schema':wire_schema,'dataset':source['id'],'kind':'study','scope':source['scope'],
                  'horizon':source['label'],'model':model,'rows':data}
            fingerprint=science.digest([PROTOCOL,source['scope'],source['label'],campaign,train,model,data])
            if db.execute('SELECT 1 FROM edge_studies WHERE input_hash=?',(fingerprint,)).fetchone():continue
            db.execute("INSERT INTO jobs(id,dataset,kind,profile,priority) VALUES(?,?, 'study',0,?)",
                       (fingerprint,source['id'],135 if campaign=='state-ablation' else 125))
            db.execute('INSERT INTO edge_studies VALUES(?,?,?,?,?,?,?,?,?,?,?)',
                (fingerprint,source['scope'],source['label'],now,train_end,max(r[1] for r in held),
                 fingerprint,science.encode(spec),science.encode(test_records),science.encode(hold_records),science.encode(physical)))
            created+=1
    return created


def certify(spec, solutions):
    models=spec['model']['families']
    if not isinstance(solutions,dict) or solutions.keys()!=models.keys():
        raise ValueError('solution coverage differs from the plan')
    rows=spec['rows']
    bounds={}
    for name,definition in models.items():
        indices=definition['indices']
        penalty=definition['ridge']
        weights=solutions[name]
        if type(weights) is not list or len(weights)!=len(indices) or any(
            type(w) not in (int,float) or not math.isfinite(w) or abs(w)>30 for w in weights):
            raise ValueError('invalid weights')
        residual=[math.fsum(row[i]*w for i,w in zip(indices,weights))-row[-1] for row in rows]
        gradient=[math.fsum(row[i]*e for row,e in zip(rows,residual))/len(rows)+penalty*w
                  for i,w in zip(indices,weights)]
        bound=math.hypot(*gradient)/penalty
        if bound>1e-8:
            raise ValueError('expanded ridge certificate failed')
        bounds[name]=bound
    return bounds


def errors(records,definition,weights):
    return [actual-base-math.fsum(vector[i]*w for i,w in zip(definition['indices'],weights))
            for vector,base,actual,_day in records]


def metrics(records,values):
    blocks={}
    for row,error in zip(records,values,strict=True):
        blocks.setdefault(row[-1],[]).append(error)
    return {**archive.metrics(values),'independent_days':len(blocks),
            'day_balanced_mae_f':statistics.mean(statistics.mean(map(abs,v)) for v in blocks.values()),
            'median_absolute_error_f':statistics.median(map(abs,values)),
            'fraction_absolute_over_5f':statistics.mean(abs(e)>5 for e in values)}


def evaluate(db,job,spec,payload, science):
    models=spec['model']['families']
    solutions=payload.get('solutions')
    bounds=certify(spec,solutions)
    saved=db.execute('SELECT calibration,interval_rows FROM edge_studies WHERE id=?',(job['id'],)).fetchone()
    selection,interval=map(json.loads,saved)
    scores={}
    for name,definition in models.items():
        vals=errors(selection,definition,solutions[name])
        scores[name]={'selection':metrics(selection,vals)}
    baseline=metrics(selection,[actual-base for _,base,actual,_ in selection])
    control=scores['control']['selection']
    # The untouched future interval cannot participate in family selection.
    chosen=min((k for k in scores if k!='control'),key=lambda k:(scores[k]['selection']['day_balanced_mae_f'],
        len(models[k]['indices']),k))
    winner=scores[chosen]
    eligible=(spec['model'].get('purpose')!='exploratory' and
              winner['selection']['day_balanced_mae_f']+0.05<
              min(control['day_balanced_mae_f'],baseline['day_balanced_mae_f'])
              and abs(winner['selection']['bias_actual_minus_forecast_f'])<=1.5)
    # Only a prospective screening arm needs interval calibration on the reserved fold.
    if spec['model'].get('purpose') != 'exploratory':
        later=errors(interval,models[chosen],solutions[chosen])
        width,days=science.interval_width([[None]*10+[row[-1]] for row in interval],later)
        winner.update(interval_half_width_f=width,interval_days=days)
    persistence = {}
    if spec['model'].get('policy'):
        persistence = {'selection_persistence':metrics(selection,
                       [actual-(50+40*x[3]) for x,_,actual,_ in selection])}
    return {'validation':'PI_RIDGE_CERTIFIED','feature_schema':spec['model']['feature_schema'], **persistence,
            'campaign':spec['model']['campaign'],'train_rows':len(spec['rows']),
            **{k:spec['model'][k] for k in ('purpose','tier','policy','question','partitions','parent','evidence_contract') if k in spec['model']},
            'prospective_eligible':eligible,'selected_family':chosen,'families':scores,
            'selection_baseline':baseline,'coefficient_error_bounds':bounds,
            'metrics':{'calibration':{'candidate':winner['selection'],'physical_baseline':baseline,'original_features':control}}}


def forecast(definition, values, weights):
    if any(values[i] is None for i in definition['indices']):
        return None
    return math.fsum(values[i]*w for i,w in zip(definition['indices'],weights))
