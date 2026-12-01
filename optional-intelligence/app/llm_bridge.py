#!/usr/bin/env python3
"""Remote-first private inference adapter with an idle-unloaded local fallback."""
import argparse
import json
import os
from pathlib import Path
import socket
import subprocess
import threading
import time
import urllib.request
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from uuid import uuid4

BASE = os.environ.get('GHOST_OLLAMA_URL', '').rstrip('/')
MODEL = os.environ.get('GHOST_OLLAMA_MODEL', 'qwen3.5:9b')
LOCAL_MODEL = 'qwen3:0.6b-gguf'
BIN = Path(os.environ.get('GHOST_LLAMA_SERVER', '/usr/local/bin/llama-server'))
GGUF = Path(os.environ.get('GHOST_LLAMA_MODEL', '/var/lib/ghost-intelligence/models/Qwen3-0.6B-Q8_0.gguf'))
FORCE = Path('/run/ghost-intelligence-force-local')
MAX_BODY = 1024 * 1024
LOCK = threading.Lock()
PROC = None
LOCAL_URL = None
LAST_LOCAL = 0.0
RETRY_AFTER = 0.0
LAST_BACKEND = None
LAST_SUCCESS = None

# Ignore proxy environment variables: telemetry goes only to the configured private endpoints.
OPENER = urllib.request.build_opener(urllib.request.ProxyHandler({}))

def request(base, path, payload=None, timeout=2):
    req = urllib.request.Request(base + path, data=None if payload is None else json.dumps(payload).encode(),
        headers={'Content-Type':'application/json','Accept':'application/json'})
    with OPENER.open(req, timeout=timeout) as r:
        return json.loads(r.read(2 * MAX_BODY))

def remote_ready():
    if FORCE.exists() or time.monotonic() < RETRY_AFTER:
        return False
    try:
        return any(m.get('name',m.get('model')) == MODEL for m in request(BASE,'/api/tags',timeout=1.5)['models'])
    except Exception:
        return False

def local_available():
    return BIN.is_file() and os.access(BIN,os.X_OK) and GGUF.is_file() and os.access(GGUF,os.R_OK)

def stop_local():
    global PROC, LOCAL_URL
    if PROC is not None:
        if PROC.poll() is None:
            PROC.terminate()
            try: PROC.wait(timeout=3)
            except subprocess.TimeoutExpired:
                PROC.kill(); PROC.wait(timeout=3)
        PROC = None; LOCAL_URL = None
        print('GHOST local fallback unloaded',flush=True)

def start_local(deadline):
    global PROC, LOCAL_URL, LAST_LOCAL
    if not local_available(): raise RuntimeError('local files unavailable')
    if PROC is None or PROC.poll() is not None:
        stop_local()
        with socket.socket() as s:
            s.bind(('127.0.0.1',0)); port=s.getsockname()[1]
        LOCAL_URL = 'http://127.0.0.1:'+str(port)
        PROC = subprocess.Popen([str(BIN),'-m',str(GGUF),'--host','127.0.0.1','--port',str(port),
              '--threads','2','--ctx-size','2048','--parallel','1','--no-webui'],
              stdin=subprocess.DEVNULL,stdout=subprocess.DEVNULL,stderr=subprocess.DEVNULL)
        print('GHOST local fallback starting',flush=True)
    until=min(deadline,time.monotonic()+25)
    while time.monotonic()<until:
        if PROC.poll() is not None: break
        try:
            if request(LOCAL_URL,'/health',timeout=1).get('status')=='ok':
                LAST_LOCAL=time.monotonic(); return
        except Exception: pass
        time.sleep(.4)
    stop_local(); raise RuntimeError('local model startup failed')

def idle_worker():
    while True:
        time.sleep(5)
        if LOCK.acquire(blocking=False):
            try:
                if PROC is not None and (PROC.poll() is not None or time.monotonic()-LAST_LOCAL>90):
                    stop_local()
            finally: LOCK.release()

def complete(p):
    global LAST_LOCAL, RETRY_AFTER, LAST_BACKEND, LAST_SUCCESS
    # Existing callers have 120s minimum request timeout. Keep a bounded budget.
    deadline=time.monotonic()+105
    messages=p['messages']
    options={'num_ctx':4096,'num_predict':max(1,min(1024,int(p.get('max_tokens',140))))}
    for k in ('temperature','top_p','top_k','seed','stop'):
        if k in p: options[k]=p[k]
    if remote_ready():
        try:
            out=request(BASE,'/api/chat',{'model':MODEL,'messages':messages,'stream':False,'think':False,'options':options},timeout=30)
            answer=out['message']['content']
            if not isinstance(answer,str) or not answer.strip() or not out.get('done'): raise ValueError('empty remote answer')
            prompt=int(out.get('prompt_eval_count') or 0); completion=int(out.get('eval_count') or 0)
            reply={'id':'chatcmpl-'+uuid4().hex,'object':'chat.completion','created':int(time.time()),'model':MODEL,
                'choices':[{'index':0,'message':{'role':'assistant','content':answer},'finish_reason':out.get('done_reason','stop')}],
                'usage':{'prompt_tokens':prompt,'completion_tokens':completion,'total_tokens':prompt+completion}}
            stop_local(); RETRY_AFTER=0; backend='ghost-ai'
        except Exception as e:
            RETRY_AFTER=time.monotonic()+30
            print('GHOST remote unavailable: '+type(e).__name__,flush=True)
            reply=None
    else: reply=None
    if reply is None:
        start_local(deadline)
        local_payload={k:p[k] for k in ('messages','temperature','top_p','top_k','seed','stop') if k in p}
        local_payload.update(model='local',stream=False,max_tokens=min(options['num_predict'],140),chat_template_kwargs={'enable_thinking':False})
        try:
            remaining=deadline-time.monotonic()
            if remaining<=0: raise TimeoutError('request budget exhausted')
            reply=request(LOCAL_URL,'/v1/chat/completions',local_payload,timeout=remaining)
            answer=reply['choices'][0]['message']['content']
            if not isinstance(answer,str) or not answer.strip(): raise ValueError('empty local answer')
            reply['model']=LOCAL_MODEL; backend='pi-local'
        except Exception:
            stop_local(); raise
        finally: LAST_LOCAL=time.monotonic()
    reply['ghost_backend']=backend
    LAST_BACKEND=backend; LAST_SUCCESS=time.time()
    print('GHOST inference completed: backend='+backend+' model='+reply['model'],flush=True)
    return reply

class Handler(BaseHTTPRequestHandler):
    def log_message(self,*args): pass
    def send_json(self,status,obj):
        raw=json.dumps(obj,ensure_ascii=False).encode()
        try:
            self.send_response(status); self.send_header('Content-Type','application/json; charset=utf-8'); self.send_header('Content-Length',str(len(raw))); self.end_headers(); self.wfile.write(raw)
        except (BrokenPipeError,ConnectionResetError): pass
    def do_GET(self):
        path=self.path.split('?')[0]
        if path not in ('/health','/v1/models'): return self.send_json(404,{'error':'unsupported path'})
        # Health must respond before the existing application's 3-second timeout.
        remote=remote_ready(); local=local_available()
        backend='ghost-ai' if remote else ('pi-local' if local else 'unavailable')
        model=MODEL if remote else LOCAL_MODEL
        if path=='/health':
            return self.send_json(200 if remote or local else 503,{'status':'ok' if remote or local else 'error','backend':backend,'model':model if remote or local else None,'remote_reachable':remote,'local_files_ready':local,'local_process_running':PROC is not None and PROC.poll() is None,'last_success_backend':LAST_BACKEND,'last_success_at':LAST_SUCCESS,'forced_local':FORCE.exists()})
        return self.send_json(200,{'object':'list','data':[{'id':model,'object':'model','owned_by':backend}] if remote or local else []})
    def do_POST(self):
        if self.path.split('?')[0]!='/v1/chat/completions': return self.send_json(404,{'error':'unsupported path'})
        try:
            n=int(self.headers.get('Content-Length','0'))
            if not 0<n<=MAX_BODY: raise ValueError('request size')
            p=json.loads(self.rfile.read(n))
            if not isinstance(p,dict) or p.get('stream') or p.get('tools'): raise ValueError('unsupported request')
            messages=p['messages']
            if not isinstance(messages,list) or not messages or any(not isinstance(m,dict) or m.get('role') not in ('system','user','assistant') or not isinstance(m.get('content'),str) for m in messages): raise ValueError('unsupported message')
            if p.get('model') not in (None,'local',MODEL,LOCAL_MODEL): raise ValueError('unsupported model')
            int(p.get('max_tokens',140))
        except (ValueError,TypeError,KeyError): return self.send_json(400,{'error':'invalid request'})
        if not LOCK.acquire(timeout=1): return self.send_json(503,{'error':'inference busy; use verified fallback'})
        try: return self.send_json(200,complete(p))
        except Exception as e:
            print('GHOST inference unavailable: '+type(e).__name__,flush=True)
            return self.send_json(502,{'error':'inference unavailable; use verified fallback'})
        finally: LOCK.release()

if __name__=='__main__':
    parser=argparse.ArgumentParser(); parser.add_argument('--port',type=int,default=8895); args=parser.parse_args()
    threading.Thread(target=idle_worker,daemon=True).start()
    print('GHOST hybrid inference bridge on port '+str(args.port),flush=True)
    ThreadingHTTPServer(('127.0.0.1',args.port),Handler).serve_forever()
