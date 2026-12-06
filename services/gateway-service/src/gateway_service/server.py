"""Threaded HTTP(S) server around GatewayApp, with SSE streaming. Optional TLS / mutual TLS."""
from __future__ import annotations

import json
import queue
import ssl
import threading
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from typing import Optional

from .api import GatewayApp


def make_ssl_context(cert: str, key: str, ca: Optional[str] = None, require_client_cert: bool = False) -> ssl.SSLContext:
    ctx = ssl.SSLContext(ssl.PROTOCOL_TLS_SERVER)
    ctx.minimum_version = ssl.TLSVersion.TLSv1_2
    ctx.load_cert_chain(cert, key)
    if ca:
        ctx.load_verify_locations(ca)
    if require_client_cert:
        ctx.verify_mode = ssl.CERT_REQUIRED
    return ctx


def serve(app: GatewayApp, host: str = "127.0.0.1", port: int = 8080, ssl_context: Optional[ssl.SSLContext] = None):
    class H(BaseHTTPRequestHandler):
        protocol_version = "HTTP/1.1"
        server_version = "kavach"
        sys_version = ""

        def log_message(self, *a):  # quiet; auditing happens in the app
            pass

        def _do(self):
            n = int(self.headers.get("Content-Length") or 0)
            body = self.rfile.read(min(n, 1_000_001)) if n else b""
            r = app.handle(self.command, self.path, dict(self.headers), body, self.client_address[0])
            if r.stream is not None:
                self._sse(r)
                return
            self.send_response(r.status)
            for k, v in r.headers.items():
                self.send_header(k, v)
            self.send_header("Content-Length", str(len(r.body)))
            self.end_headers()
            self.wfile.write(r.body)

        def _sse(self, r):
            self.send_response(200)
            for k, v in r.headers.items():
                self.send_header(k, v)
            self.send_header("Connection", "keep-alive")
            self.end_headers()
            c = r.stream
            try:
                self.wfile.write(b": connected\n\n"); self.wfile.flush()
                while True:
                    try:
                        kind, data = c.q.get(timeout=15)
                        self.wfile.write(f"event: {kind}\ndata: {json.dumps(data, default=str)}\n\n".encode())
                    except queue.Empty:
                        self.wfile.write(b": hb\n\n")
                    self.wfile.flush()
            except (BrokenPipeError, ConnectionResetError, OSError):
                pass
            finally:
                app.hub.remove(c)

        do_GET = do_POST = _do

    srv = ThreadingHTTPServer((host, port), H)
    srv.daemon_threads = True
    if ssl_context:
        srv.socket = ssl_context.wrap_socket(srv.socket, server_side=True)
    return srv


def serve_in_thread(srv) -> threading.Thread:
    t = threading.Thread(target=srv.serve_forever, daemon=True)
    t.start()
    return t
