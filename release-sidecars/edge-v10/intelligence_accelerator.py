"""Qualify a fixed residual graph on certified intelligence study predictions."""
import base64
from contextlib import closing
import json
import math
from pathlib import Path
import re
import sqlite3
import statistics
import struct
import sys

import edge
import intelligence_research as intelligence


def cases(db):
    for job, raw_spec, raw_result, raw_eval in db.execute("""
        SELECT j.id,s.spec,j.result,s.calibration FROM jobs j JOIN edge_studies s USING(id)
        WHERE j.state='finished' AND json_extract(s.spec,'$.model.protocol')=?
          AND json_extract(s.spec,'$.model.campaign')='intelligence-initial'
        ORDER BY j.id
    """, (intelligence.POLICY,)):
        spec=json.loads(raw_spec)
        model=spec['model']
        if model['source_model'] not in ('cabin_temp_60m','soc_180m','pack_temp_180m','trip_soc_consumption'):
            continue
        evaluation=json.loads(raw_eval)
        control=model['families']['control']['indices']
        coefficients=dict(zip(control,json.loads(raw_result)['solutions']['control'],strict=True))
        features=[i for i in control if i!=0]
        if len(features)>3:
            continue
        centers={i:statistics.mean(row[i] for row in spec["rows"]) for i in features}
        offset=coefficients.get(0,0.0)+math.fsum(coefficients[i]*centers[i] for i in features)
        weights=[0.0]*31
        for feature,index in enumerate(features):
            positive=2*feature
            negative=positive+1
            weights[4*positive+feature]=1.
            weights[4*negative+feature]=-1.
            weights[24+positive]=coefficients[index]
            weights[24+negative]=-coefficients[index]
        rows=[[*(r[0][i]-centers[i] for i in features),*([0.0]*(3-len(features))),r[1]+offset] for r in evaluation]
        for row,original in zip(rows,evaluation,strict=True):
            expected=original[1]+math.fsum(original[0][i]*coefficients[i] for i in control)
            if abs(edge.calculate(row,weights)-expected)>1e-10:
                raise ValueError("Centered residual is not algebraically equivalent")
        yield {"source":job,"horizon":spec["horizon"],"units":model["units"],"model":model["source_model"],
               "rows":rows,"weights":weights,"labels":[r[2] for r in evaluation]}


def verify(cases, receipts, trace):
    by_id={case['source']:case for case in cases}
    if len(receipts)!=len(by_id) or {r['source'] for r in receipts}!=by_id.keys():
        raise ValueError('Receipt set does not match the frozen studies')
    result=[]
    for index,receipt in enumerate(receipts):
        case=by_id[receipt['source']]
        count=len(case['rows'])
        reference=[edge.calculate(row,case['weights']) for row in case['rows']]
        trace_block=re.search(rf'qnn-case-{index} begin rows={count} fixed-shape=[0-9]+\r?\n(.*?)qnn-case-{index} end',
                              trace,re.DOTALL)
        dsp=bool(trace_block and '2 nodes delegated out of 2 nodes with 1 partitions' in trace_block[1] and
                 'QnnDsp <I> QnnGraph_execute done. status 0x0' in trace_block[1])
        gpu=receipt.get('gpu',{})
        htp=receipt.get('htp_requested',{}) if dsp else {}
        results={}
        for backend,values,timing in (('cpu',receipt.get('cpu_f32'),receipt.get('cpu_ns')),
                                     ('gpu',gpu.get('outputs_f32'),gpu.get('dispatch_readback_ns')),
                                     ('htp',htp.get('outputs_f32'),htp.get('invoke_ns'))):
            if not values:
                results[backend]={'status':receipt.get(f'{backend}_error','missing runtime or numerical proof')}
                continue
            predicted=struct.unpack(f'<{count}f',base64.b64decode(values,validate=True))
            gap=max(abs(a-b) for a,b in zip(predicted,reference,strict=True))
            if not all(map(math.isfinite,predicted)) or gap>.0005:
                results[backend]={'status':'outside strict numerical tolerance','max_disagreement':gap}
                continue
            results[backend]={'max_disagreement':gap,'execution_phase_ns':timing,
                              'mae':statistics.mean(abs(a-b) for a,b in zip(predicted,case['labels'],strict=True))}
        result.append({'model':case['model'],'windows':count,'units':case['units'],'results':results})
    return result


if __name__=='__main__':
    with closing(sqlite3.connect('file:/var/lib/ghost-research-lab-pi/edge.sqlite3?mode=ro',uri=True)) as db:
        items=list(cases(db))
    if sys.argv[1]=='export':
        keep=('source','horizon','rows','weights')
        result={'cases':[{k:item[k] for k in keep} for item in items]}
    else:
        receipts,trace,manifest=(Path(path).read_text(encoding='utf-8-sig') for path in sys.argv[2:5])
        frozen={item['source'] for item in json.loads(manifest)['cases']}
        result=verify([item for item in items if item['source'] in frozen],json.loads(receipts),trace)
    print(json.dumps(result,separators=(',',':'),allow_nan=False))
