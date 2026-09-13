"""
A minimal local storefront used to integration/e2e-test the real add-store
-> parse -> DB pipeline without depending on any external site. Run
standalone: python tests/mock_store_server.py [port]
"""
import json
import sys
from http.server import BaseHTTPRequestHandler, HTTPServer
from pathlib import Path

FIXTURES = Path(__file__).parent / "fixtures"

HOMEPAGE_HTML = """<!DOCTYPE html>
<html><head><title>Nightfall Apparel</title></head>
<body><h1>Nightfall Apparel</h1></body></html>
"""


class MockStoreHandler(BaseHTTPRequestHandler):
    def log_message(self, format, *args):
        pass  # keep test output quiet

    def do_GET(self):
        if self.path.startswith("/products.json"):
            body = (FIXTURES / "shopify_products.json").read_bytes()
            self.send_response(200)
            self.send_header("Content-Type", "application/json")
            self.end_headers()
            self.wfile.write(body)
        elif self.path in ("/", ""):
            self.send_response(200)
            self.send_header("Content-Type", "text/html")
            self.end_headers()
            self.wfile.write(HOMEPAGE_HTML.encode())
        else:
            self.send_response(404)
            self.end_headers()


def run(port: int = 8899):
    server = HTTPServer(("127.0.0.1", port), MockStoreHandler)
    server.serve_forever()


if __name__ == "__main__":
    port = int(sys.argv[1]) if len(sys.argv) > 1 else 8899
    run(port)
