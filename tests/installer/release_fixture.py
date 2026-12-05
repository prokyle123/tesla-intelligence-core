"""Serve the locally built release assets over HTTPS in a disposable guest."""
import functools
import http.server
import ssl
import sys

cert, key, directory = sys.argv[1:]
handler = functools.partial(http.server.SimpleHTTPRequestHandler, directory=directory)
context = ssl.SSLContext(ssl.PROTOCOL_TLS_SERVER)
context.load_cert_chain(cert, key)
with http.server.ThreadingHTTPServer(("127.0.0.2", 443), handler) as server:
    server.socket = context.wrap_socket(server.socket, server_side=True)
    server.serve_forever()
