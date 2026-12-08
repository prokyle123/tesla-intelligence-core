#!/usr/bin/env python3
"""Read-only GHOST GENESIS status dashboard. No external dependencies."""
import argparse
import html
import hashlib
import json
import math
import sqlite3
import subprocess
import time
from contextlib import closing
from datetime import datetime, timezone
from http.server import BaseHTTPRequestHandler, HTTPServer
from pathlib import Path

import edge_dashboard
import genesis_neural

ROOT = Path.home() / '.local/share/ghost-genesis'
QUEUE = Path('/var/lib/ghost-research-lab-pi/edge.sqlite3')
SERVICES = ['memory', 'reasoning', 'prospective', 'discovery', 'validation', 'autonomous']


def readonly(path):
    db = sqlite3.connect(path.resolve().as_uri() + '?mode=ro', uri=True, timeout=2)
    db.execute('PRAGMA query_only=ON')
    return db


def load_report(name, errors):
    try:
        with (ROOT / name).open(encoding='utf-8') as f:
            data = json.load(f)
        if not isinstance(data, dict):
            raise ValueError('Expected object')
        return data
    except (OSError, ValueError) as exc:
        errors.append(name + ': ' + type(exc).__name__)
        return {}


def choose(item, keys):
    return {k: item.get(k) for k in keys}


def snapshot():
    now = time.time()
    out = {'now': now, 'archive': {}, 'queue': [], 'workers': [], 'timers': [],
           'assessments': {}, 'discovery': [], 'campaigns': [], 'prospective': [],
           'decisions': [], 'reports': {}, 'errors': []}
    errors = out['errors']
    try:
        with closing(readonly(ROOT / 'scientific-memory.sqlite3')) as db:
            out['archive'] = dict(db.execute('SELECT kind,count(*) FROM evidence GROUP BY kind'))
            twins = []
            regimes = set()
            rows = db.execute("""SELECT sha256,payload FROM evidence WHERE kind='thermal_twin_experiment_v1'
                                 ORDER BY CAST(substr(json_extract(CAST(payload AS TEXT),'$.policy'),
                                    length('thermal-twin-rc-v')+1) AS INTEGER) DESC,
                                    coalesce(json_extract(CAST(payload AS TEXT),'$.trained_at'),created_at) DESC
                                 LIMIT 32""")
            for checksum,payload in rows:
                if hashlib.sha256(payload).hexdigest() != checksum:
                    errors.append('Thermal twin experiment checksum mismatch')
                    continue
                experiment = json.loads(payload)
                regime = experiment['regime']
                if regime in regimes:
                    continue
                regimes.add(regime)
                twins.append(choose(experiment,('regime','status','generation','visits','physical_model',
                                                'horizons','evidence')))
            out['thermal_twin'] = twins

            out['archive_bytes'] = sum(p.stat().st_size for p in ROOT.glob('scientific-memory.sqlite3*') if p.is_file())
            row = db.execute("SELECT sha256,payload FROM evidence WHERE kind='accelerator_calibration_v1' ORDER BY created_at DESC LIMIT 1").fetchone()
            if row:
                checksum,payload = row
                if hashlib.sha256(payload).hexdigest() != checksum:
                    errors.append('Accelerator calibration checksum mismatch')
                else:
                    c=json.loads(payload)
                    out['calibration']={'verified_cases':c.get('verified_cases'),'physical_dsp_executions':c.get('physical_dsp_executions'),
                        'cases':[choose(f,('rows','cpu_median_ns','htp_cold_verified_ns','htp_warm_verified_ns','repeated_batch_preference')) for f in c.get('cases',[])]}
    except (OSError, sqlite3.Error, ValueError, TypeError) as exc:
        errors.append('Scientific archive: ' + type(exc).__name__)
    try:
        with closing(readonly(QUEUE)) as db:
            out['queue'] = [dict(kind=k, state=s, count=n) for k,s,n in db.execute('SELECT kind,state,count(*) FROM jobs GROUP BY kind,state')]
            out['genesis_neural'] = genesis_neural.safe_snapshot(db,now)
            db.row_factory = sqlite3.Row
            for worker_id,seen,raw in db.execute('SELECT id,seen,capabilities FROM workers ORDER BY seen DESC LIMIT 32'):
                try:
                    w = json.loads(raw)
                    group = w.get('intelligence_class')
                    if group not in ('mobile','desktop'):
                        continue
                    monitor = w.get('monitoring') or {}
                    if not isinstance(monitor, dict):
                        monitor = {}
                    age = now - float(seen)
                    state=edge_dashboard.worker_status(db,{'id':worker_id,'stale':not 0<=age<=120,**w},now)
                    out['workers'].append(dict(group=group, age_seconds=round(age), online=0 <= age <= 120,
                         tier=w.get('tier'), battery_pct=monitor.get('battery_pct'), battery_f=monitor.get('battery_f'),
                         active_backend=monitor.get('active_backend'), cpu_pct=monitor.get('cpu_pct'),
                         gpu_pct=monitor.get('gpu_utilization_pct'),npu_pct=monitor.get('npu_utilization_pct'),**state))
                except (ValueError, TypeError, AttributeError):
                    errors.append('A worker heartbeat could not be decoded')
            out['desktop_cuda']=edge_dashboard.desktop_status(QUEUE.with_name('snapshot.json'),now)
    except (OSError, sqlite3.Error) as exc:
        errors.append('Research queue: ' + type(exc).__name__)
    for name, filename, max_age in [('reasoning','research-intelligence.json',1800),
            ('discovery','model-discovery.json',7500), ('validation','research-validation.json',1500),
            ('prospective','prospective-research.json',1500), ('autonomous','autonomous-campaigns.json',3900)]:
        r = load_report(filename, errors)
        stamp = r.get('updated_at',r.get('updated'))
        age = round(now-stamp) if isinstance(stamp,(float,int)) and math.isfinite(stamp) else None
        out['reports'][name] = {'age_seconds':age, 'stale': age is None or age < -60 or age > max_age}
        if name == 'reasoning':
            out['assessments'] = r.get('classifications',{})
        elif name == 'discovery':
            out['discovery'] = [choose(f,('model','family','classification','gain_over_ridge','units')) for f in r.get('findings',[])]
        elif name == 'validation':
            out['campaigns'] = [choose(f,('model','state','reported_backend','best_candidate','gain_over_reference','units')) for f in r.get('distributed_campaigns',[])]
            for f in r.get('prospective_experiments',[]):
                item = choose(f,('experiment','captured','nonoverlapping','resolved_nonoverlapping','minimum_evidence_met','gain_celsius','counts'))
                item['production_mae'] = (f.get('production') or {}).get('day_balanced_mae')
                item['candidate_mae'] = (f.get('candidate') or {}).get('day_balanced_mae')
                out['prospective'].append(item)
        elif name == 'autonomous':
            out['decisions'] = [choose(f,('model','preferred_worker','state')) for f in r.get('decisions',[])]
    try:
        units = ['ghost-genesis-'+n+'.timer' for n in SERVICES]
        result = subprocess.run(['systemctl','--user','show','--property=Id,ActiveState,SubState',*units],
                                capture_output=True,text=True,timeout=4,check=True)
        for block in result.stdout.strip().split('\n\n'):
            fields = dict(line.split('=',1) for line in block.splitlines() if '=' in line)
            if fields.get('Id') in units:
                out['timers'].append(dict(name=fields['Id'].removeprefix('ghost-genesis-').removesuffix('.timer'),
                     active=fields.get('ActiveState')=='active',state=fields.get('SubState')))
    except (OSError,subprocess.SubprocessError) as exc:
        errors.append('Timer status: '+type(exc).__name__)
    return out


def esc(v):
    return html.escape('Unavailable' if v is None else str(v),quote=True)


def num(v, digits=3):
    return f'{v:.{digits}f}' if isinstance(v,(int,float)) and math.isfinite(v) else '—'


def label(v):
    return esc(v).replace('_',' ')


def table(headers, rows):
    if not rows:
        return '<p class="muted">No records available.</p>'
    return '<div class="scroll"><table><thead><tr>'+''.join('<th>'+esc(x)+'</th>' for x in headers)+'</tr></thead><tbody>'+''.join('<tr>'+''.join('<td>'+str(x)+'</td>' for x in row)+'</tr>' for row in rows)+'</tbody></table></div>'


def pill(text, good=False):
    return '<span class="pill '+('good' if good else '')+'">'+esc(text)+'</span>'


def render(d):
    a=d['archive']; q=d['queue']; workers=d['workers']
    finished=sum(x['count'] for x in q if x['state']=='finished') if q else None
    pending=sum(x['count'] for x in q if x['state'] in ('queued','leased')) if q else None
    online=len({w['group'] for w in workers if w['online']})
    metrics=[('Evidence records',sum(a.values()) if a else None,'Archive count, not a fresh integrity test'),
             ('Archived studies',a.get('completed_study'),'Scientific memory'),
             ('Captured shadow forecasts',a.get('prospective_forecast_v1',0) if a else None,'Raw count; may overlap'),
             ('Verified distributed results',a.get('distributed_result_v1',0) if a else None,'Archived result records'),
             ('Worker classes online',online if 'Research queue: ' not in ' '.join(d['errors']) else None,'Mobile / desktop; heartbeat ≤120s'),
             ('Pending research jobs',pending,'Queued and leased'),
             ('Completed queue jobs',finished,'Existing research system'),
             ('Active GENESIS timers',sum(t['active'] for t in d['timers']) if d['timers'] else None,'Of six configured schedules')]
    tiles=''.join('<div class="metric"><small>'+esc(n)+'</small><strong>'+esc(v)+'</strong><span>'+esc(note)+'</span></div>' for n,v,note in metrics)
    statuses=''
    for worker in workers:
        active=worker.get('current_job') or {}
        upcoming=worker.get('next_eligible') or worker.get('next_when_available') or {}
        receipt=worker.get('last_successful_result') or {}
        progress=(f"{active['checkpoint']} / {active['progress_total']}" if active.get('progress_total') else None)
        gain=receipt.get('paired_mae_gain')
        details=[('Heartbeat',f"{worker['age_seconds']} s · Tier {worker['tier']}"),
                 ('Reason',worker.get('idle_reason')),('Current job',active.get('purpose') or active.get('kind')),
                 ('Progress',progress),('Next workload',upcoming.get('purpose') or upcoming.get('kind')),
                 ('CPU / GPU / NPU %',' / '.join(str(num(worker.get(k),1)) for k in ('cpu_pct','gpu_pct','npu_pct'))),
                 ('Battery',f"{num(worker['battery_pct'],0)}% · {num(worker['battery_f'],1)}°F" if worker['battery_pct'] is not None else None),
                 ('Last verified result',label(receipt.get('validation')) if receipt.get('validation') else None),
                 ('Paired MAE gain',f"{num(gain)} {receipt.get('comparison_units') or ''}" if gain is not None else None)]
        statuses+=('<div class="node"><div><b>'+esc(worker['group'].title())+'</b> '+pill(label(worker['state']),worker['online'])
                   +'</div>'+''.join('<p>'+esc(label_)+' · '+esc(value)+'</p>' for label_,value in details if value)+'</div>')
    twin_rows = []
    for experiment in d.get('thermal_twin', ()):
        label_ = label(experiment['regime'])
        generation = experiment['generation'][:12]
        horizons = experiment.get('horizons') or {}
        if not horizons:
            twin_rows.append([esc(label_), esc(generation), esc(label(experiment['status'])),
                              esc(experiment['visits']), '—', '—'])
            continue
        for minutes in (5,15,30):
            evidence = horizons.get(str(minutes), {})
            twin_rows.append([esc(label_), esc(generation), esc(str(minutes)+' min · shadow'),
                              esc(evidence.get('holdout')), num((evidence.get('ensemble') or {}).get('mae_f')),
                              num((evidence.get('metrics') or {}).get('recovery_form',{}).get('mae_f'))])
    twin_table = table(['Regime','Generation','Evidence','Visits','Ensemble MAE °F','Recovery MAE °F'],twin_rows)
    cuda=d.get('desktop_cuda')
    if cuda:
        running=cuda.get('current_job') or {}
        queued=cuda.get('next_eligible') or {}
        statuses+=('<div class="node"><div><b>TITAN X CUDA</b> '+pill(label(cuda['state']),not cuda['stale'])+'</div>'
                   +'<p>'+esc(cuda.get('reason'))+'</p><p>GPU utilization · '+num(cuda.get('gpu_utilization_pct'),1)+'%</p>'
                   +(('<p>Current job · '+esc(running.get('objective') or running.get('kind'))+'</p>') if running else '')
                   +(('<p>Next workload · '+esc(queued.get('objective') or queued.get('kind'))+'</p>') if queued else '')
                   +'</div>')
    statuses=statuses or '<p class="muted">No worker heartbeat records available.</p>'
    prospective=table(['Experiment','Captured','Nonoverlap','Resolved','Production MAE °C','Candidate MAE °C','Evidence gate'],[
        [label(f['experiment']),esc(f['captured']),esc(f['nonoverlapping']),esc(f['resolved_nonoverlapping']),num(f['production_mae']),num(f['candidate_mae']),pill('Minimum met' if f['minimum_evidence_met'] else 'Collecting',f['minimum_evidence_met'])] for f in d['prospective']])
    campaigns=table(['Target','Verification','Reported backend','Best family','Gain vs reference'],[
        [label(f['model']),pill(f['state'],f['state']=='verified'),esc(f['reported_backend']),label(f['best_candidate']),num(f['gain_over_reference'],5)+' '+esc(f['units'] or '')] for f in d['campaigns']])
    decisions=table(['Target','Preferred worker','Scheduler decision'],[[label(f['model']),esc(f['preferred_worker']),label(f['state'])] for f in d['decisions']])
    discovery=table(['Target','Family','Result','Gain vs ridge'],[[label(f['model']),label(f['family']),label(f['classification']),num(f['gain_over_ridge'],5)+' '+esc(f['units'] or '')] for f in d['discovery']])
    assessments=''.join('<div class="barrow"><span>'+label(k)+'</span><b>'+esc(v)+'</b></div><div class="track"><div style="width:'+str(round(100*v/max(1,sum(d['assessments'].values())),1))+'%"></div></div>' for k,v in d['assessments'].items()) or '<p class="muted">No assessments available.</p>'
    timers=''.join('<div class="barrow"><span>'+label(t['name'])+'</span>'+pill(t['state'],t['active'])+'</div>' for t in d['timers']) or '<p class="muted">Timer status unavailable.</p>'
    freshness=''.join('<div class="barrow"><span>'+label(k)+'</span>'+pill('Unavailable' if v['age_seconds'] is None else ('Stale · ' if v['stale'] else 'Fresh · ')+str(round(v['age_seconds']/60,1))+' min',not v['stale'])+'</div>' for k,v in d['reports'].items())
    errors=''.join('<div>'+esc(x)+'</div>' for x in d['errors'])
    warnings=('<div class="warning"><b>Partial data / source warnings</b>'+errors+'</div>') if errors else ''
    if any(v['stale'] for v in d['reports'].values()):
        warnings+='<div class="warning">One or more reports are stale or unavailable. Counts and findings may refer to different snapshot times.</div>'
    cal=d.get('calibration',{})
    def ms(v):
        return num(v/1e6,2) if isinstance(v,(int,float)) else '—'
    calibration=table(['Rows','CPU ms','NPU warm ms','NPU cold ms','Preference'],[[esc(f['rows']),ms(f['cpu_median_ns']),ms(f['htp_warm_verified_ns']),ms(f['htp_cold_verified_ns']),esc(f['repeated_batch_preference'])] for f in cal.get('cases',[])])
    calibration_note=('Archived physical DSP executions: '+esc(cal.get('physical_dsp_executions'))+'. Measured calibration, not current chip utilization.') if cal else 'Calibration unavailable.'
    neural=d.get('genesis_neural',{})
    neural_table=table(['Reported backend','Accepted jobs','Numerically checked rows','Elapsed seconds','HTP invoke seconds'],[[esc(k),esc(v['jobs']),esc(v['inferences']),num(v['compute_ns']/1e9,3),num(v['invoke_ns']/1e9,3)] for k,v in neural.get('backends',{}).items()])
    neural_note=esc(neural.get('state','Unavailable'))+' · queued '+esc(neural.get('counts',{}).get('queued',0))+' · Tier A only; hardware reported, numerical outputs independently verified.'
    stamp=datetime.fromtimestamp(d['now'],timezone.utc).strftime('%Y-%m-%d %H:%M:%S UTC')
    return f'''<!doctype html><html lang="en"><head><meta charset="utf-8"><meta name="viewport" content="width=device-width,initial-scale=1"><meta http-equiv="refresh" content="30"><title>GHOST | GENESIS Research Intelligence</title><style>
:root{{color-scheme:dark;--bg:#080f17;--panel:#111d29;--line:#283a4a;--text:#e4edf5;--muted:#91a6b9;--green:#54dfac}}*{{box-sizing:border-box}}body{{margin:0;background:var(--bg);color:var(--text);font:14px/1.55 system-ui,sans-serif}}main{{max-width:1450px;margin:auto;padding:26px}}header{{display:flex;justify-content:space-between;align-items:flex-end;flex-wrap:wrap;gap:12px;border-bottom:1px solid var(--line);padding-bottom:18px;margin-bottom:20px}}h1{{font-size:clamp(24px,4vw,42px);letter-spacing:.06em;margin:0}}h2{{font-size:16px;margin:0 0 14px}}p{{margin:6px 0}}.eyebrow{{color:var(--green);font-size:11px;font-weight:700;letter-spacing:.19em}}.muted,small{{color:var(--muted)}}.metrics{{display:grid;grid-template-columns:repeat(4,minmax(0,1fr));gap:12px;margin:18px 0}}.metric,.panel,.node{{background:var(--panel);border:1px solid var(--line);border-radius:12px;padding:16px}}.metric strong{{display:block;font-size:30px;font-variant-numeric:tabular-nums;line-height:1.4;color:var(--green)}}.metric span{{display:block;font-size:11px;color:var(--muted)}}.grid{{display:grid;grid-template-columns:1fr 1fr;gap:14px;margin:14px 0}}.wide{{grid-column:1/-1}}.pill{{display:inline-block;padding:3px 9px;border:1px solid var(--line);border-radius:20px;font-size:11px;color:var(--muted)}}.good{{color:var(--green);border-color:#285d50}}.node{{margin:8px 0;background:#0c1721}}.node p{{font-size:12px;color:var(--muted)}}.scroll{{overflow-x:auto}}table{{border-collapse:collapse;width:100%;text-align:left;font-size:12px}}th,td{{padding:10px 8px;border-bottom:1px solid var(--line);vertical-align:top}}th{{color:var(--muted);font-size:11px;white-space:nowrap}}td{{overflow-wrap:anywhere}}.barrow{{display:flex;justify-content:space-between;gap:10px;padding:5px 0;align-items:center}}.track{{height:7px;background:#263646;border-radius:9px;margin:0 0 8px;overflow:hidden}}.track div{{height:100%;background:var(--green)}}.warning{{border:1px solid #73552f;border-radius:9px;padding:10px;color:#ffd698;margin:8px 0}}footer{{padding:14px 0;color:var(--muted);font-size:12px}}@media(max-width:900px){{.metrics{{grid-template-columns:repeat(2,minmax(0,1fr))}}.grid{{grid-template-columns:1fr}}main{{padding:14px}}}}@media(max-width:420px){{.metric strong{{font-size:23px}}.metric{{padding:11px}}}}
</style></head><body><main><header><div><div class="eyebrow">GHOST INTELLIGENCE / RESEARCH LAB</div><h1>GENESIS</h1><p class="muted">Autonomous scientific research · Read-only observability</p></div><div><div class="pill">TAILNET ONLY</div><p class="muted">{esc(stamp)} · refresh 30s</p></div></header>{warnings}<section class="metrics">{tiles}</section><div class="grid"><section class="panel wide"><h2>Prospective scientific validation</h2>{prospective}<p class="muted">Nonoverlapping windows are not necessarily statistically independent. The preliminary gate requires 50 resolved nonoverlapping windows across 7 UTC days. See report freshness below.</p></section><section class="panel"><h2>Distributed compute workers</h2>{statuses}</section><section class="panel"><h2>Autonomous campaign decisions</h2>{decisions}<p class="muted">Waiting for fresh evidence is an expected state.</p></section><section class="panel wide"><h2>Distributed scientific results</h2>{campaigns}<p class="muted">Development-cohort results are exploratory, not production approval.</p></section><section class="panel"><h2>Scientific reasoning</h2>{assessments}</section><section class="panel"><h2>Scheduled research services</h2>{timers}<p class="muted">Timer activity does not establish successful execution.</p></section><section class="panel wide"><h2>Mathematical model discovery</h2>{discovery}</section><section class="panel wide"><h2>Thermal digital twin</h2>{twin_table}<p class="muted">Retrospective holdout evidence from the Pi scientific archive.</p></section><section class="panel wide"><h2>Continuous neural model discovery</h2>{neural_table}<p class="muted">{neural_note}</p></section><section class="panel wide"><h2>Physical accelerator calibration</h2>{calibration}<p class="muted">{calibration_note}</p></section><section class="panel"><h2>Report freshness</h2>{freshness}</section><section class="panel"><h2>Research queue</h2>{table(['Kind','State','Count'],[[esc(x['kind']),esc(x['state']),esc(x['count'])] for x in q])}</section></div><footer>GENESIS · Read-only dashboard · No vehicle controls or model promotion controls · No external scripts or telemetry exports.</footer></main></body></html>'''


class Handler(BaseHTTPRequestHandler):
    def setup(self):
        super().setup()
        self.connection.settimeout(5)
    def do_GET(self):
        if self.path not in ('/','/api/status'):
            self.send_error(404)
            return
        try:
            data=snapshot()
            if self.path=='/api/status':
                body=json.dumps(data,allow_nan=False).encode()
                ctype='application/json; charset=utf-8'
            else:
                body=render(data).encode()
                ctype='text/html; charset=utf-8'
        except Exception as exc:
            print('Dashboard snapshot failed:',type(exc).__name__,flush=True)
            self.send_error(503,'Research status unavailable')
            return
        self.send_response(200)
        self.send_header('Content-Type',ctype)
        self.send_header('Content-Length',str(len(body)))
        self.send_header('Cache-Control','no-store')
        self.send_header('X-Content-Type-Options','nosniff')
        self.send_header('X-Frame-Options','DENY')
        self.send_header('Content-Security-Policy',"default-src 'none'; style-src 'unsafe-inline'; frame-ancestors 'none'; base-uri 'none'; form-action 'none'")
        self.end_headers()
        self.wfile.write(body)
    def log_message(self,*args):
        pass


def selftest():
    d={'now':time.time(),'archive':{'completed_study':15},'queue':[], 'workers':[], 'timers':[], 'assessments':{},'discovery':[], 'campaigns':[], 'prospective':[], 'decisions':[], 'reports':{}, 'errors':['<script>bad</script>']}
    page=render(d)
    assert 'GENESIS' in page and '&lt;script&gt;bad&lt;/script&gt;' in page and '<script>bad</script>' not in page
    assert 'Read-only' in page
    print('Dashboard renderer and escaping: PASS')


if __name__=='__main__':
    p=argparse.ArgumentParser(); p.add_argument('--bind'); p.add_argument('--port',type=int,default=8778); p.add_argument('--selftest',action='store_true'); p.add_argument('--check',action='store_true')
    args=p.parse_args()
    if args.selftest:
        selftest()
    elif args.check:
        data=snapshot(); render(data); print(json.dumps({'archive':data['archive'],'timers':data['timers'],'errors':data['errors']},indent=2));
        if data['errors']: raise SystemExit(1)
    else:
        if not args.bind or args.bind in ('0.0.0.0','::',''):
            p.error('Specific bind address required')
        print('GENESIS dashboard listening on',args.bind,args.port,flush=True)
        HTTPServer((args.bind,args.port),Handler).serve_forever()
