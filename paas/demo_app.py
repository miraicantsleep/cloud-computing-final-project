"""Demo app: answers every GET with "ok" and echoes the customer in X-Customer.

The customer comes from the X-Customer request header; without one (or with spaces or other
odd characters in it), no X-Customer header is sent. Listens on the port given as the first
argument, default 8080.
"""
import re
import sys
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer


class Handler(BaseHTTPRequestHandler):
    def do_GET(self):
        customer = self.headers.get("X-Customer", "")
        body = b"ok\n"
        self.send_response(200)
        if re.fullmatch(r"[A-Za-z0-9_.-]+", customer):
            self.send_header("X-Customer", customer)
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)

    def log_message(self, *args):
        pass


if __name__ == "__main__":
    ThreadingHTTPServer(("0.0.0.0", int(sys.argv[1]) if len(sys.argv) > 1 else 8080), Handler).serve_forever()
