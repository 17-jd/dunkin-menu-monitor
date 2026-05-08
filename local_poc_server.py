"""Local server for the bounded bug bounty PoC dashboard.

Serves static files from the repo and exposes /api/refresh using the same
limited test dataset as the Vercel function.
"""

import json
from http.server import SimpleHTTPRequestHandler, ThreadingHTTPServer

from api.refresh import fetch_fleet


class LocalPocHandler(SimpleHTTPRequestHandler):
    def do_GET(self):
        if self.path.split("?", 1)[0] == "/api/refresh":
            try:
                body = json.dumps(fetch_fleet()).encode("utf-8")
                self.send_response(200)
                self.send_header("Content-Type", "application/json")
                self.send_header("Cache-Control", "no-store")
                self.send_header("Content-Length", str(len(body)))
                self.end_headers()
                self.wfile.write(body)
            except Exception as exc:
                body = json.dumps({"error": str(exc)}).encode("utf-8")
                self.send_response(500)
                self.send_header("Content-Type", "application/json")
                self.send_header("Cache-Control", "no-store")
                self.send_header("Content-Length", str(len(body)))
                self.end_headers()
                self.wfile.write(body)
            return

        if self.path == "/poc":
            self.path = "/bug-bounty-poc.html"
        super().do_GET()


def main():
    server = ThreadingHTTPServer(("127.0.0.1", 8125), LocalPocHandler)
    print("Bounded PoC dashboard: http://localhost:8125/poc")
    server.serve_forever()


if __name__ == "__main__":
    main()
