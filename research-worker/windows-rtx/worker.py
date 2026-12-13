"""Windows EDGE desktop CUDA worker; only Pi-issued residual-model studies."""
import argparse, base64, ctypes, gzip, hashlib, json, math, os, pathlib, re, shutil, subprocess, sys, time, urllib.request, urllib.error
HOME=pathlib.Path(__file__).resolve().parent
MODES={'pause':(0,0,0),'eco':(.10,65,1),'light':(.25,70,2),'balanced':(.50,74,3),'high':(.80,78,4),'maximum':(1.,80,4)}
VERSION='edge-thermal-relu-v1'; POLICY='intelligence-residual-v1'; BACKEND='NVIDIA CUDA'
HEX=re.compile(r'[0-9a-f]{64}')

def write_json(path,value):
    tmp=path.with_name(path.name+'.'+str(os.getpid())+'.tmp'); tmp.write_text(json.dumps(value),encoding='utf-8'); os.replace(tmp,path)
def mode():
    try: return (HOME/'mode.txt').read_text(encoding='utf-8-sig').strip().lower()
    except OSError: return 'pause'
def ac_power():
    class State(ctypes.Structure):
        _fields_=[('ac',ctypes.c_ubyte),('flag',ctypes.c_ubyte),('pct',ctypes.c_ubyte),('status',ctypes.c_ubyte),('life',ctypes.c_uint32),('full',ctypes.c_uint32)]
    s=State()
    return bool(ctypes.windll.kernel32.GetSystemPowerStatus(ctypes.byref(s))) and s.ac==1, (s.pct if s.pct<=100 else None)
def smi():
    exe=shutil.which('nvidia-smi') or r'C:\Windows\System32\nvidia-smi.exe'
    raw=subprocess.check_output([exe,'--query-gpu=index,name,uuid,temperature.gpu,utilization.gpu,power.draw,memory.used,memory.total','--format=csv,noheader,nounits'],timeout=5,text=True,creationflags=getattr(subprocess,'CREATE_NO_WINDOW',0))
    for line in raw.splitlines():
        v=[x.strip() for x in line.split(',')]
        if len(v)!=8 or 'RTX 3070' not in v[1]: continue
        def num(x):
            try: return float(x)
            except ValueError: return None
        return dict(index=int(v[0]),name=v[1],uuid=v[2],temp=num(v[3]),util=num(v[4]),power=num(v[5]),memory=num(v[6]),total=num(v[7]))
    raise RuntimeError('RTX 3070 not detected by nvidia-smi')
def guard(selected,hot=False):
    duty,limit,tier=MODES.get(selected,MODES['pause']); plugged,pct=ac_power()
    m={'profile':selected,'charging':'Connected AC' if plugged else 'On battery','active_backend':'Paused','phase':'idle'}
    if pct is not None: m['battery_pct']=pct
    if not tier or not plugged: return 0,m,hot,None,'Manual pause' if not tier else 'AC power required'
    try:
        g=smi()
        for dst,src in [('gpu_temp_c','temp'),('gpu_utilization_pct','util'),('gpu_power_w','power'),('gpu_memory_mib','memory')]:
            if g[src] is not None: m[dst]=g[src]
        if g['temp'] is None or g['util'] is None or g['memory'] is None or g['total'] is None: raise RuntimeError('Incomplete GPU telemetry')
        hot=g['temp']>=limit or (hot and g['temp']>limit-6)
        if hot: return 0,m,hot,g,'GPU cooling'
        if g['util']>=85 or g['total']-g['memory']<768: return 0,m,hot,g,'GPU busy or low free VRAM'
        m['active_backend']=BACKEND
        return tier,m,hot,g,'Ready'
    except Exception as e: return 0,m,hot,None,'GPU monitoring unavailable: '+type(e).__name__

class Client:
    def __init__(self,base,key):
        # Avoid proxying private telemetry. Reject non-tailnet or public endpoints.
        import ipaddress, urllib.parse
        u=urllib.parse.urlparse(base)
        if u.scheme!='http' or not u.hostname or ipaddress.ip_address(u.hostname) not in ipaddress.ip_network('100.64.0.0/10') or u.port!=8767 or u.path not in ('','/') or u.username or u.password or u.query or u.fragment: raise ValueError('Expected private Tailnet EDGE URL on port 8767')
        if not HEX.fullmatch(key): raise ValueError('Invalid enrollment key')
        self.base=base.rstrip('/'); self.key=key
        class NoRedirect(urllib.request.HTTPRedirectHandler):
            def redirect_request(self,*args,**kwargs): return None
        self.opener=urllib.request.build_opener(urllib.request.ProxyHandler({}),NoRedirect())
    def request(self,path,data=None,lease=None,raw=False):
        headers={'Authorization':'Bearer '+self.key}
        if lease: headers['X-Edge-Lease']=lease
        body=None
        if data is not None: body=json.dumps(data,allow_nan=False,separators=(',',':')).encode(); headers['Content-Type']='application/json'
        with self.opener.open(urllib.request.Request(self.base+path,data=body,headers=headers),timeout=20) as r:
            b=r.read(8_000_001)
            if len(b)>8_000_000: raise ValueError('Oversized response')
            return b if raw else json.loads(b)

def solve(spec,device='cuda:0'):
    import torch
    if device.startswith('cuda') and not torch.cuda.is_available(): raise RuntimeError('CUDA unavailable; no CPU substitution')
    model=spec['model']; rows=spec['rows']; families=model['families']
    if spec['kind']!='study' or model.get('protocol')!=POLICY or model.get('worker_class')!='desktop': raise ValueError('Unsupported assignment')
    if not 1<=len(rows)<=100000 or not 1<=len(families)<=64: raise ValueError('Assignment exceeds local bounds')
    out={}
    for name,f in families.items():
        inds=f['indices']; lam=float(f['ridge'])
        if not 1<=len(inds)<=64 or not 0<lam<=100 or any(type(i) is not int or i<0 for i in inds): raise ValueError('Invalid ridge definition')
        x=torch.tensor([[row[i] for i in inds] for row in rows],dtype=torch.float64,device=device)
        y=torch.tensor([row[-1] for row in rows],dtype=torch.float64,device=device)
        if not torch.isfinite(x).all().item() or not torch.isfinite(y).all().item(): raise ValueError('Nonfinite input')
        n=len(rows); a=x.T@x/n+lam*torch.eye(len(inds),dtype=torch.float64,device=device); b=x.T@y/n
        w=torch.linalg.solve(a,b)
        bound=torch.linalg.vector_norm(x.T@(x@w-y)/n+lam*w).item()/lam
        values=w.tolist()
        if not math.isfinite(bound) or bound>1e-9 or any(not math.isfinite(z) or abs(z)>30 for z in values): raise ValueError('Local ridge certificate failed')
        out[name]=values
    if device.startswith('cuda'): torch.cuda.synchronize()
    return out

def benchmark():
    g=smi(); os.environ['CUDA_VISIBLE_DEVICES']=g['uuid']; import torch
    if not torch.cuda.is_available(): raise RuntimeError('CUDA not available')
    print('CUDA device:',torch.cuda.get_device_name(0),'PyTorch:',torch.__version__)
    rows=[[1.,(i%31)/30.,.3+(i%7)*.02] for i in range(1024)]
    spec={'kind':'study','rows':rows,'model':{'protocol':POLICY,'worker_class':'desktop','families':{'test':{'indices':[0,1],'ridge':.2}}}}
    a=solve(spec,'cpu'); b=solve(spec)
    gap=max(abs(x-y) for x,y in zip(a['test'],b['test']))
    if gap>1e-9: raise RuntimeError('CPU/CUDA mismatch')
    print('PASS: real CUDA solve; CPU parity gap',gap)

def run():
    import msvcrt
    lock=(HOME/'worker.lock').open('a+b'); lock.seek(0); lock.write(b'0'); lock.flush(); lock.seek(0)
    try: msvcrt.locking(lock.fileno(),msvcrt.LK_NBLCK,1)
    except OSError: print('Worker already running'); return
    cfg=json.loads((HOME/'config.json').read_text(encoding='utf-8-sig')); c=Client(cfg['url'],(HOME/'key.txt').read_text().strip())
    hot=False; qualified=False; next_work=0.; failures=0; completed=0; last=None
    while True:
        selected=mode(); tier,m,hot,g,reason=guard(selected,hot)
        if tier and time.monotonic()<next_work: tier=0; reason='Duty cycle cooldown'
        if tier and not qualified:
            try:
                os.environ['CUDA_VISIBLE_DEVICES']=g['uuid']; import torch
                if not torch.cuda.is_available() or 'RTX 3070' not in torch.cuda.get_device_name(0): raise RuntimeError('CUDA device qualification failed')
                qualified=True
            except Exception as e: tier=0; reason='CUDA unavailable'; print(reason,type(e).__name__,flush=True)
        m['reason']=reason[:80]; m['phase']='ready' if tier else 'paused'; m['gpu_dispatch']=False
        if not tier: m['active_backend']='Paused'
        packet={'version':VERSION,'device':'RTX 3070 Laptop','tier':tier,'checkpoint':0,'intelligence_protocol':POLICY,'accelerators':'NVIDIA CUDA / PyTorch FP64','monitoring':m}
        try:
            response=c.request('/api/edge/v1/poll',packet); failures=0
            write_json(HOME/'status.json',dict(at=time.time(),mode=selected,reason=reason,completed=completed,last_receipt=last,gpu=g))
            stamp = time.strftime('%H:%M:%S')
            gpu_info = (
                f"GPU {g['temp']} C | Load {g['util']}% | "
                f"Power {g['power']} W | VRAM {g['memory']} MiB"
                if g else "GPU idle or unavailable"
            )
            state = (
                reason if not tier else
                ("Assignment received" if response.get('job')
                 else "Waiting for compatible research job")
            )
            print(f"[{stamp}] {selected.upper()} | {state} | {gpu_info} | Completed: {completed}", flush=True)
            if not tier or not response.get('job'):
                time.sleep(5 if tier else 3)
                continue
            job,lease=response['job'],response['lease']
            if not HEX.fullmatch(job) or not HEX.fullmatch(lease): raise ValueError('Malformed lease')
            start=time.perf_counter_ns(); data=gzip.decompress(c.request('/api/edge/v1/dataset/'+job,lease=lease,raw=True))
            if len(data)>8_000_000 or hashlib.sha256(data).hexdigest()!=response['sha256']: raise ValueError('Dataset checksum mismatch')
            spec=json.loads(data)
            if spec.get('dataset')!=response['dataset']: raise ValueError('Dataset identity mismatch')
            # Recheck policy immediately before dispatch; leases can safely expire if paused.
            tier2,_,hot,_,_=guard(mode(),hot)
            if not tier2: continue
            t=time.perf_counter_ns(); solutions=solve(spec); elapsed=time.perf_counter_ns()-t
            result={'job':job,'lease':lease,'dataset':response['dataset'],'sha256':response['sha256'],'version':VERSION,'backend':BACKEND,'duration_ms':max(1,math.ceil(elapsed/1e6)),'steps':len(solutions),'inferences':0,'compute_ns':elapsed,'solutions':solutions}
            if result['duration_ms']>60000: raise ValueError('Computation exceeded server time contract')
            reply=c.request('/api/edge/v1/result',result); receipt=reply['receipt']
            if receipt.get('job')!=job or receipt.get('validation')!='PI_INTELLIGENCE_CERTIFIED' or receipt.get('backend')!=BACKEND: raise ValueError('Unexpected certification receipt')
            last={k:receipt.get(k) for k in ('job','validation','backend','domain','decision','compute_ns','at')}; completed+=1
            with (HOME/'receipts.jsonl').open('a',encoding='utf-8') as f: f.write(json.dumps(last)+'\n')
            duty=MODES.get(mode(),MODES['pause'])[0]; work=(time.perf_counter_ns()-start)/1e9
            next_work=time.monotonic()+max(.2,work*(1/duty-1)) if duty else time.monotonic()+5
            print('CERTIFIED',job[:12],receipt.get('domain'),round(elapsed/1e6,2),'ms',flush=True)
        except urllib.error.HTTPError as e:
            print('EDGE HTTP',e.code,flush=True)
            if e.code in (400,403,404,422):
                print('Contract or enrollment rejected; pausing. Check Pi service and credentials.',flush=True); (HOME/'mode.txt').write_text('pause')
            time.sleep(10)
        except (OSError,TimeoutError) as e:
            failures+=1; print('Connection/IO unavailable:',type(e).__name__,flush=True); time.sleep(min(60,2**min(failures,6)))
        except Exception as e:
            print('Worker stopped claiming:',type(e).__name__,str(e)[:150],flush=True); (HOME/'mode.txt').write_text('pause'); time.sleep(5)

if __name__=='__main__':
    p=argparse.ArgumentParser(); p.add_argument('action',choices=['run','benchmark']); a=p.parse_args(); (run if a.action=='run' else benchmark)()
