"""
Local mock of a Shopify storefront's PUBLIC search endpoints, for the
Playwright research test. Products are clearly fake fixtures ("E2E ...").

  GET /robots.txt                 allows everything
  GET /search/suggest.json?q=..   predictive search (products whose title shares a query word)
  GET /products/<handle>.js       product detail (prices in paise, variants)
"""
from __future__ import annotations

import json
import re
from http.server import BaseHTTPRequestHandler
from urllib.parse import parse_qs, urlparse

PRODUCTS = [
    {"id": 9001, "handle": "e2e-asus-tuf", "title": "E2E ASUS TUF Gaming F15 RTX 4060 16GB DDR5 512GB SSD 15.6\" 144Hz", "vendor": "ASUS",
     "type": "Laptop", "price": 8499000, "options": ["Title"], "variants": [{"id": 1, "title": "Default", "price": 8499000, "available": True}]},
    {"id": 9002, "handle": "e2e-acer-nitro", "title": "E2E Acer Nitro V RTX 4050 16GB DDR5 512GB SSD laptop", "vendor": "Acer",
     "type": "Laptop", "price": 7299000, "options": ["Title"], "variants": [{"id": 2, "title": "Default", "price": 7299000, "available": True}]},
    {"id": 9003, "handle": "e2e-hp-victus", "title": "E2E HP Victus RTX 4060 gaming laptop", "vendor": "HP",
     "type": "Laptop", "price": 8899000, "options": ["Title"], "variants": [{"id": 3, "title": "Default", "price": 8899000, "available": True}]},
    {"id": 9101, "handle": "e2e-oversized-tee", "title": "E2E Oversized T-Shirt", "vendor": "E2E Tees", "type": "Oversized T-Shirt",
     "price": 69900, "body": "<p>100% combed cotton, 240 GSM.</p>", "options": [{"name": "Size", "values": ["M", "L"]}],
     "variants": [{"id": 11, "title": "M", "options": ["M"], "price": 69900, "available": True},
                  {"id": 12, "title": "L", "options": ["L"], "price": 69900, "available": False}]},
    {"id": 9102, "handle": "e2e-relaxed-tee", "title": "E2E Relaxed Fit Cotton T-Shirt", "vendor": "E2E Tees", "type": "T-Shirt",
     "price": 89900, "options": [{"name": "Size", "values": ["M"]}], "variants": [{"id": 21, "title": "M", "options": ["M"], "price": 89900, "available": True}]},
]


def _words(s: str) -> set[str]:
    return set(re.findall(r"[a-z0-9]+", s.lower()))


class MockDiscoveryStoreHandler(BaseHTTPRequestHandler):
    def log_message(self, *args):
        pass

    def _json(self, body, status=200):
        data = json.dumps(body).encode()
        self.send_response(status)
        self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(data)))
        self.end_headers()
        self.wfile.write(data)

    def do_GET(self):
        url = urlparse(self.path)
        if url.path == "/robots.txt":
            data = b"User-agent: *\nDisallow: /admin\n"
            self.send_response(200)
            self.send_header("Content-Type", "text/plain")
            self.end_headers()
            self.wfile.write(data)
        elif url.path == "/search/suggest.json":
            q = _words(parse_qs(url.query).get("q", [""])[0]) - {"e2e"}
            hits = [p for p in PRODUCTS if q & _words(p["title"] + " " + p["type"])]
            self._json({"resources": {"results": {"products": [{
                "id": p["id"], "handle": p["handle"], "title": p["title"], "vendor": p["vendor"], "type": p["type"],
                "price": f"{p['price'] / 100:.2f}", "price_min": f"{p['price'] / 100:.2f}", "price_max": f"{p['price'] / 100:.2f}",
                "available": any(v["available"] for v in p["variants"]), "body": p.get("body", ""), "tags": [],
                "url": f"/products/{p['handle']}?_pos=1", "variants": [],
            } for p in hits[:10]]}}})
        elif url.path.startswith("/products/") and url.path.endswith(".js"):
            handle = url.path[len("/products/"):-3]
            p = next((x for x in PRODUCTS if x["handle"] == handle), None)
            if p is None:
                return self._json({"error": "not found"}, 404)
            self._json({"id": p["id"], "title": p["title"], "handle": p["handle"], "vendor": p["vendor"], "type": p["type"],
                        "description": p.get("body", ""), "options": p["options"], "images": [], "variants": p["variants"]})
        else:
            self._json({"error": "not found"}, 404)
