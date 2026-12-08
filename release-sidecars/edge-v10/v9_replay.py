"""Build and verify EDGE inference replays on sealed development trajectories."""
from bisect import bisect_left
from contextlib import closing
import base64
import hashlib
import json
import math
from pathlib import Path
import re
import sqlite3
import struct
import sys
import time

PROTOCOL = 'edge-trajectory-replay-v1'
MAX_ROWS = 8192
BACKENDS = ('ARM CPU','OpenGL ES GPU')
import genesis_neural


def inputs(root, db):
    import edge_exploration
    import edge_science
    from ghost_tesla_ai.research_lab import archive

    seed=json.loads((root/'discovery-v7.json').read_text(encoding='utf-8-sig'))
    days=sorted({int(v['rows'][0][0]//86400) for v in seed['visits']})
    late=days[-max(3,len(days)//4)]*86400
    with edge_science.reader(root/'archive.sqlite3') as archives:
        reserved=set.union(*(edge_exploration.sealed_days(archives,'level1',h,86400) for h in ('h3','h6')))
    for label in ('h3','h6'):
        earlier=db.execute("""SELECT j.id,j.result,s.physical,s.train_end,s.created FROM jobs j
            JOIN edge_studies s USING(id) WHERE j.kind='train' AND j.state='finished' AND s.horizon=?
            AND json_extract(s.spec,'$.model.policy')='measured-trajectory-residual-v1'
            AND json_extract(s.spec,'$.model.failure_evidence.policy') IS NOT NULL
            ORDER BY s.train_end,s.created,j.id LIMIT 3""",(label,)).fetchall()
        if not earlier:
            continue
        hours=int(label[1:])
        cutoff=max(m[3] for m in earlier)
        panel=[]
        used=set()
        for visit in seed['visits']:
            rows=visit['rows']
            day=int(rows[0][0]//86400)
            if rows[0][0]<=cutoff or rows[-1][0]>=late or reserved.intersection(range(day,int(rows[-1][0]//86400)+1)):
                continue
            times=[row[0] for row in rows]
            after=times[0]
            for issue,pack,ambient,power in rows:
                if issue<after or issue in used:
                    continue
                after=issue+60
                label_index=bisect_left(times,issue+hours*3600)
                if label_index<len(rows) and times[label_index]<=issue+hours*3600+150:
                    used.add(issue)
                    panel.append(([issue,times[label_index],pack,ambient,power,rows[label_index][1]],day))
        panel.sort(key=lambda item:item[0][0])
        if len({day for _,day in panel})<4 or len(panel)>MAX_ROWS:
            continue
        for source,result,physics,_,_ in earlier:
            weights=json.loads(result)['weights']
            fit=json.loads(physics)
            rows=[[round((r[2]-r[3])/40,7),round(r[4]/2,7),round((r[2]-50)/40,7),
                   round(archive.predict(r,fit['rate'],fit['heat'],horizon=hours)+fit['residual'],7)] for r,_ in panel]
            yield {'horizon':label,'source':source,'rows':rows,'weights':weights,
                   'labels':[r[-1] for r,_ in panel],'days':[day for _,day in panel],
                   'persistence':[r[2] for r,_ in panel],
                   'observations':len(panel),'day_count':len({day for _,day in panel})}


def add(db, cases, version, schema, now):
    created=0
    for case in cases:
        identifier=hashlib.sha256(json.dumps([PROTOCOL,case['source'],case['rows']],separators=(',',':')).encode()).hexdigest()
        if db.execute('SELECT 1 FROM jobs WHERE id=?',(identifier,)).fetchone():
            continue
        scope=case.get('scope','level1')
        model={'version':version,'protocol':PROTOCOL,'weights':case['weights'],'tier':'A',
               'campaign':case.get('campaign','trajectory-model-disagreement'),'purpose':'exploratory',
               'question':case.get('question','Does the fixed neural residual agree across execution backends on later charging visit-days?'),
               'train_source':case['source'],'development_days':case['day_count']}
        if case.get('genesis'):
            model['genesis'] = case['genesis']
        spec={'schema':schema,'dataset':identifier,'kind':'replay','scope':scope,'horizon':case['horizon'],
              'model':model,'rows':case['rows']}
        encode=lambda value:json.dumps(value,separators=(',',':'),allow_nan=False)
        db.execute("INSERT INTO jobs(id,dataset,kind,profile,priority) VALUES(?,?,'replay',0,160)",(identifier,identifier))
        db.execute('INSERT INTO edge_studies VALUES(?,?,?,?,?,?,?,?,?,?,?)',
            (identifier,scope,case['horizon'],now,0,0,identifier,encode(spec),
             encode({'actual':case['labels'],'days':case['days']}),'[]','{}'))
        created+=1
    return created


def twin_case(archives):
    if not archives.execute("SELECT 1 FROM sqlite_master WHERE name='thermal_twin_experiments'").fetchone():
        return
    row = archives.execute("""SELECT report FROM thermal_twin_experiments
        WHERE regime='parked_unplugged' ORDER BY newest DESC,recorded_at DESC LIMIT 1""").fetchone()
    replay = json.loads(row[0]) if row else {}
    case = replay.get('mobile_replay')
    if not case or len(set(case['days'])) < 3:
        return
    return {'horizon':'m15','source':replay['generation'],'rows':case['rows'],'scope':'thermal_recovery',
            'weights':case['weights'],'labels':case['observed'],'days':case['days'],
            'persistence':[row[4] for row in replay['worker_studies']['15'][1]],
            'observations':len(case['rows']),'day_count':len(set(case['days'])),
            'campaign':'thermal-twin-mobile-replay-v1',
            'question':'Does the phone reproduce the frozen compact recovery residual in a repeated FP32 benchmark batch?'}


def twin_inputs(archives):
    case = twin_case(archives)
    if case:
        rows = case['rows']
        yield {**case,'rows':[rows[i % len(rows)] for i in range(MAX_ROWS)]}


def verify(spec, calibration, payload, predict, archive):
    rows, weights=spec['rows'],spec['model']['weights']
    genesis = spec['model'].get('genesis') or {}
    experimental = genesis.get('policy') == genesis_neural.POLICY
    htp = payload.get('backend') == genesis_neural.BACKEND
    allowed = BACKENDS + ((genesis_neural.BACKEND,) if experimental else ())
    if payload.get('backend') not in allowed or payload.get('steps')!=0 or payload.get('inferences')!=len(rows):
        raise ValueError('Replay shape or backend differs from assignment')
    encoded=payload.get('predictions_f32')
    if not isinstance(encoded,str) or len(encoded)!=4*((4*len(rows)+2)//3):
        raise ValueError('Invalid replay prediction envelope')
    raw=base64.b64decode(encoded,validate=True)
    if len(raw)!=4*len(rows):
        raise ValueError('Invalid replay byte count')
    outputs=struct.unpack('<'+'f'*len(rows),raw)
    maximum=max(abs(x-predict(row,weights)) for x,row in zip(outputs,rows,strict=True))
    if not all(map(math.isfinite,outputs)) or maximum>(genesis_neural.TOLERANCE if htp else .005):
        raise ValueError('Replay failed Pi numerical verification')
    actual=calibration['actual']
    campaign=spec['model'].get('campaign','trajectory-model-disagreement')
    if campaign == 'thermal-twin-mobile-replay-v1':
        # Every repeated row must pass parity. Only the original measured visits count in the science metrics.
        rows = rows[:len(actual)]
        outputs = outputs[:len(actual)]
    baseline=archive.metrics([y-row[3] for y,row in zip(actual,rows,strict=True)])
    duration=payload.get('duration_ms')
    compute=payload.get('replay_compute_ns')
    if type(duration) is not int or not 1<=duration<=60000 or type(compute) is not int or not 0<compute<=60_000_000_000:
        raise ValueError('Invalid measured replay timing')
    phases=payload.get('accelerator_timing')
    timing={k:phases[k] for k in ('setup_ns','upload_ns','dispatch_readback_ns')
            if type(phases) is dict and type(phases.get(k)) is int and 0<=phases[k]<=compute}
    metadata = {}
    if experimental:
        import statistics
        from collections import defaultdict
        groups = defaultdict(list)
        baseline_groups = defaultdict(list)
        for y,x,row,day in zip(actual,outputs,rows,calibration['days'],strict=True):
            groups[day].append(abs(y-x))
            baseline_groups[day].append(abs(y-row[3]))
        metadata = {'genesis_variant':genesis.get('variant'),'genesis_parent':genesis.get('parent'),
                    'genesis_parent_mae_f':genesis.get('parent_mae_f'),
                    'day_balanced_mae_f':statistics.mean(map(statistics.mean,groups.values())),
                    'day_balanced_baseline_f':statistics.mean(map(statistics.mean,baseline_groups.values())),
                    'backend_evidence':'device-reported; Pi checked every numerical output'}
    if htp:
        if type(phases) is not dict or type(phases.get('invoke_ns')) is not int or not 0<phases['invoke_ns']<=compute:
            raise ValueError('Missing bounded HTP invocation timing')
        if phases.get('precision')!='FP16' or phases.get('hardware_evidence')!='delegate_requested':
            raise ValueError('Missing HTP execution declaration')
        for k in ('invoke_ns','prepare_ns','output_ns','init_ns','compile_ns','remote_ns'):
            if type(phases.get(k)) is int and 0<=phases[k]<=compute: timing[k]=phases[k]
        timing['precision']='FP16'
        timing['hardware_evidence']='delegate_requested'
        timing['reused_batches']=min(8,max(0,int(phases.get('reused_batches',0))))
    return {**metadata,'validation':'PI_TRAJECTORY_REPLAY_VERIFIED','tier':'A','prospective_eligible':False,
            'campaign':campaign,'development_observations':len(actual),
            'backend':payload['backend'],'steps':0,'inferences':payload['inferences'],'duration_ms':duration,
            'compute_ns':compute,'max_pi_disagreement_f':maximum,'accelerator_timing':timing,
            'development_days':len(set(calibration['days'])),
            'metrics':{'development':archive.metrics([y-x for y,x in zip(actual,outputs,strict=True)]),
                       'physical_baseline':baseline},
            'backend_reason':str(payload.get('backend_reason',''))[:160]}


def hardware_acceptance(cases, receipts, trace, benchmark, predict):
    from ghost_tesla_ai.research_lab import archive

    by_source = {case['source']:case for case in cases}
    if len(receipts) != len(by_source) or {r['source'] for r in receipts} != by_source.keys():
        raise ValueError('Physical replay case set differs from the sealed assignments')
    backends = ('ARM CPU', 'Adreno 830', 'Qualcomm HTP')
    totals = {backend:{'rows':0,'compute_ns':0,'max_gap_f':0.0} for backend in backends}
    results = []
    for index, receipt in enumerate(receipts):
        case = by_source[receipt['source']]
        rows, labels = case['rows'], case['labels']
        count = len(rows)
        htp, gpu = receipt['htp_requested'], receipt['gpu']
        marker = re.search(
            rf'qnn-case-{index} begin rows={count} fixed-shape={htp["shape"]}\r?\n(.*?)qnn-case-{index} end',
            trace, re.DOTALL)
        delegate = '2 nodes delegated out of 2 nodes with 1 partitions'
        execution = 'QnnDsp <I> QnnGraph_execute done. status 0x0'
        if not marker or delegate not in marker[1] or execution not in marker[1]:
            raise ValueError(f'Missing complete QNN delegation and successful DSP execution for case {index}')
        if receipt['rows'] != count or receipt['horizon'] != case['horizon']:
            raise ValueError(f'Unexpected hardware receipt identity for case {index}')
        reference = [predict(row,case['weights']) for row in rows]
        result = {'source':case['source'], 'horizon':case['horizon'], 'rows':count,
                  'days':case['day_count'], 'htp_shape':htp['shape'],
                  'dsp_executions':marker[1].count(execution),
                  'persistence_mae_f':archive.metrics([y-p for y,p in zip(labels,case['persistence'],strict=True)])['mae_f'],
                  'baseline_mae_f':archive.metrics([y-r[3] for y,r in zip(labels,rows,strict=True)])['mae_f']}
        metrics = {}
        for backend, encoded, elapsed in zip(backends,
                (receipt['cpu_f32'], gpu['outputs_f32'], htp['outputs_f32']),
                (receipt['cpu_ns'], gpu['dispatch_readback_ns'], htp['invoke_ns']), strict=True):
            output = struct.unpack(f'<{count}f',base64.b64decode(encoded,validate=True))
            gap = max(abs(x-y) for x,y in zip(output,reference,strict=True))
            if not all(map(math.isfinite,output)) or gap>.0005 or type(elapsed) is not int or elapsed<=0:
                raise ValueError(f'{backend} numerical or timing verification failed in case {index}')
            totals[backend]['rows'] += count
            totals[backend]['compute_ns'] += elapsed
            totals[backend]['max_gap_f'] = max(gap,totals[backend]['max_gap_f'])
            metrics[backend] = {'mae_f':archive.metrics([y-x for y,x in zip(labels,output,strict=True)])['mae_f'],
                                'max_gap_f':gap}
        result['backends'] = metrics
        results.append(result)
    timings = [{'rows':row['rows'],'cpu_ns':row['cpu_ns'],
                'adreno_cold_ns':row['gpu']['cold_estimate_ns'],
                'adreno_dispatch_readback_ns':row['gpu']['dispatch_readback_ns'],
                'htp_warm_ns':row['htp_requested']['warm_ns'],
                'htp_compile_ns':row['htp_requested']['compile_ns']} for row in benchmark]
    return {'protocol':PROTOCOL,'validated_at':time.time(),'tier':'A','results':results,'backends':totals,
            'benchmark':timings,'qualification_tolerance_f':.0005}


if __name__=='__main__':
    import edge
    root=Path('/var/lib/ghost-research-lab-pi')
    with closing(sqlite3.connect(root/'edge.sqlite3',timeout=3)) as db:
        if sys.argv[1] in ('export-twin','accept-twin-hardware'):
            with closing(sqlite3.connect((root/'archive.sqlite3').as_uri()+'?mode=ro',uri=True,timeout=3)) as research:
                case=twin_case(research)
            if not case:
                sys.exit('No frozen thermal twin development replay is available')
            cases=[case]
        else:
            cases=list(inputs(root,db))
        if sys.argv[1]=='queue':
            with db:
                print('queued',add(db,cases,edge.VERSION,edge.SCHEMA,time.time()))
        elif sys.argv[1] in ('accept-hardware','accept-twin-hardware'):
            receipts,trace,benchmark=(Path(file).read_text(encoding='utf-8-sig') for file in sys.argv[2:5])
            result=hardware_acceptance(cases,json.loads(receipts),trace,json.loads(benchmark),edge.calculate)
            with db:
                key=('v9_accelerator_acceptance' if sys.argv[1]=='accept-hardware'
                     else 'thermal_twin_accelerator_acceptance:'+cases[0]['source'])
                db.execute("INSERT OR REPLACE INTO edge_science_state VALUES(?,?)",
                           (key,edge.encode(result).decode()))
            print(edge.encode(result).decode())
        else:
            public=['horizon','source','rows','weights','observations','day_count']
            print(json.dumps({'cases':[{k:c[k] for k in public} for c in cases]},separators=(',',':')))
