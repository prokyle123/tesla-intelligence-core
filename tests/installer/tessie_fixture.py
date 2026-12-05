"""HTTPS fake vehicle source for the disposable Debian installation test."""
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
import json
import ssl
import sys
import time


class Handler(BaseHTTPRequestHandler):
    def do_GET(self):
        if self.headers.get('Authorization') != 'Bearer disposable-fixture':
            # Deliberately echo garbage to verify installer error redaction.
            status, body = 401, {'error':'fixture-secret-must-not-be-logged'}
        elif self.path == '/vehicles':
            status, body = 200, [{'vin':'AAAAAAAAAAAA00001'}, {'vin':'AAAAAAAAAAAA00002'}]
        else:
            now = int(time.time()*1000)
            status, body = 200, {'state':'online', 'charge_state':{'timestamp':now,'battery_level':62},
                                 'drive_state':{'timestamp':now,'shift_state':'P'},
                                 'climate_state':{'timestamp':now,'outside_temp':12}}
        data = json.dumps(body).encode()
        self.send_response(status)
        self.send_header('Content-Type','application/json')
        self.send_header('Content-Length',str(len(data)))
        self.end_headers()
        self.wfile.write(data)

    def log_message(self, *_):
        pass


server = ThreadingHTTPServer(('127.0.0.1',443),Handler)
context = ssl.SSLContext(ssl.PROTOCOL_TLS_SERVER)
context.load_cert_chain(sys.argv[1],sys.argv[2])
server.socket = context.wrap_socket(server.socket,server_side=True)
server.serve_forever()
