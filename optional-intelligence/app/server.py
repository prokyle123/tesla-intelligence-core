#!/usr/bin/env python3
"""Private GHOST Intelligence dashboard, stdlib-only, read-only GHOST source."""
import argparse, json, os, sys, threading, time
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from urllib.parse import urlsplit
sys.path.insert(0,str(Path(__file__).resolve().parent))
import intel_core as core
UI=Path(__file__).resolve().parent/'index.html'
ASK_LOCK=threading.Lock()
CACHE_LOCK=threading.Lock()
REPORT_CACHE={'at':0,'data':None}

class Handler(BaseHTTPRequestHandler):
    server_version='GhostIntelligence/1.0'
    def log_message(self, fmt, *args):
        print('%s %s' %(self.log_date_time_string(),fmt%args),flush=True)
    def reply(self,code,body,kind='application/json; charset=utf-8'):
        raw=body if isinstance(body,bytes) else json.dumps(body,ensure_ascii=False,allow_nan=False).encode('utf-8')
        self.send_response(code)
        self.send_header('Content-Type',kind)
        self.send_header('X-Content-Type-Options','nosniff')
        self.send_header('X-Frame-Options','DENY')
        self.send_header('Cache-Control','no-store')
        self.send_header('Content-Security-Policy',"default-src 'self'; script-src 'self' 'unsafe-inline'; style-src 'self' 'unsafe-inline'; connect-src 'self'; img-src 'self' data:; base-uri 'none'; frame-ancestors 'none'")
        self.send_header('Content-Length',str(len(raw)))
        self.end_headers(); self.wfile.write(raw)
    def do_GET(self):
        path=urlsplit(self.path).path
        if path in ('/','/index.html'):
            return self.reply(200,UI.read_bytes(),'text/html; charset=utf-8')
        if path=='/api/health':
            return self.reply(200,{'ok':True,'version':'1.0','ts':time.time(),'source_access':core.safety_probe()['source_readable']})
        if path=='/api/briefing':  # GHOST-BRIEFING-ROUTE-V3
            try:
                import briefing_v3
                return self.reply(200,briefing_v3.read_cache())
            except Exception as e:
                return self.reply(503,{'error':'briefing unavailable','type':type(e).__name__})
        if path=='/api/report':
            try:
                # Coalesce multiple tabs/mobile requests. Existing Tesla data usually arrives ~1/min.
                with CACHE_LOCK:
                    if REPORT_CACHE['data'] is None or time.monotonic()-REPORT_CACHE['at']>=45:
                        REPORT_CACHE['data']=core.snapshot()
                        REPORT_CACHE['at']=time.monotonic()
                    data=REPORT_CACHE['data']
                return self.reply(200,data)
            except Exception as e:return self.reply(503,{'error':'source unavailable','type':type(e).__name__})
        self.reply(404,{'error':'Not found'})
    def do_POST(self):
        if urlsplit(self.path).path!='/api/ask':return self.reply(404,{'error':'Not found'})
        # Defense in depth against cross-site POSTs on a private Tailnet dashboard.
        origin=self.headers.get('Origin')
        host=self.headers.get('Host','')
        if origin and urlsplit(origin).netloc!=host:return self.reply(403,{'error':'origin rejected'})
        if self.headers.get('X-GHOST-Intelligence')!='1':return self.reply(403,{'error':'header required'})
        if not self.headers.get('Content-Type','').startswith('application/json'):
            return self.reply(415,{'error':'JSON required'})
        try: n=int(self.headers.get('Content-Length','0'))
        except ValueError:n=0
        if not 0<n<=1500:return self.reply(413,{'error':'input too large'})
        try:
            request=json.loads(self.rfile.read(n))
            question=request.get('question')
            if not ASK_LOCK.acquire(blocking=False):return self.reply(429,{'error':'A GHOST answer is already being generated.'})
            try: answer=core.ask(question, bool(request.get('local_ai',True)))
            finally:ASK_LOCK.release()
            return self.reply(200,answer)
        except (ValueError,TypeError) as e:
            return self.reply(400,{'error':str(e)[:180]})
        except Exception as e:
            return self.reply(503,{'error':'data source temporarily unavailable','type':type(e).__name__})

if __name__=='__main__':
    ap=argparse.ArgumentParser();ap.add_argument('--host',default='127.0.0.1');ap.add_argument('--port',type=int,default=8794)
    args=ap.parse_args()
    print('GHOST Intelligence dashboard: http://%s:%s' %(args.host,args.port),flush=True)
    ThreadingHTTPServer((args.host,args.port),Handler).serve_forever(poll_interval=.25)
