import os
from http.server import BaseHTTPRequestHandler, HTTPServer

VERSION = os.environ.get("BOT_VERSION", "dev")


class Handler(BaseHTTPRequestHandler):
    def do_GET(self):
        if self.path != "/health":
            self.send_response(404)
            self.end_headers()
            return
        self.send_response(200)
        self.end_headers()
        self.wfile.write(b"ok")

    def log_message(self, fmt, *args):
        print("rust-e2e:", fmt % args, flush=True)


print(f"noscape rust e2e ready version={VERSION}", flush=True)
HTTPServer(("0.0.0.0", 8080), Handler).serve_forever()
