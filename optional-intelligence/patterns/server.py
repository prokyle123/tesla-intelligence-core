#!/usr/bin/env python3
"""Private local preview/API for GHOST Pattern Discovery."""
import argparse
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
import json
from pathlib import Path


def handler(state, panel):
    class H(BaseHTTPRequestHandler):
        def do_GET(self):
            if self.path in ("/health", "/api/patterns"):
                if self.path=="/health":
                    data=b'{"ok":true,"service":"ghost-pattern-discovery"}'
                else:
                    p=state/"latest.json"
                    data=p.read_bytes() if p.is_file() else b'{"ok":false,"message":"No completed scan yet"}'
                self.send_response(200)
                self.send_header("Content-Type","application/json; charset=utf-8")
                self.send_header("Cache-Control","no-store")
            elif self.path=="/":
                data=panel.read_bytes()
                self.send_response(200)
                self.send_header("Content-Type","text/html; charset=utf-8")
                self.send_header("Cache-Control","no-store")
                self.send_header("X-Content-Type-Options","nosniff")
                self.send_header("Content-Security-Policy","default-src 'self'; style-src 'self' 'unsafe-inline'; script-src 'self' 'unsafe-inline'; object-src 'none'; frame-ancestors 'self'")
            else:
                self.send_error(404)
                return
            self.send_header("Content-Length",str(len(data)))
            self.end_headers()
            self.wfile.write(data)

        def do_POST(self):
            self.send_error(405)

        def log_message(self, fmt, *args):
            pass
    return H


if __name__=="__main__":
    parser=argparse.ArgumentParser()
    parser.add_argument("--state",default="/var/lib/ghost-pattern-discovery")
    parser.add_argument("--port",type=int,default=8897)
    args=parser.parse_args()
    root=Path(__file__).resolve().parent
    server=ThreadingHTTPServer(("127.0.0.1",args.port),handler(Path(args.state),root/"panel.html"))
    print("Local-only pattern preview: http://127.0.0.1:%d"%args.port,flush=True)
    server.serve_forever()
