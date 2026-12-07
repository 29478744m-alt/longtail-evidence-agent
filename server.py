"""LongTail Evidence Agent — HTTP server + dashboard.

Stdlib only. Serves:
  GET /              dashboard (static/index.html)
  GET /api/cards     evidence cards JSON (cached 60s; ?refresh=1 forces)
  GET /api/health    {"ok": true, "mode": ...}
"""

from __future__ import annotations

import json
import os
import time
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from urllib.parse import parse_qs, urlparse

import agent

ROOT = Path(__file__).parent
CACHE: dict = {"at": 0.0, "data": None}
CACHE_TTL = 60


def get_payload(refresh: bool = False) -> dict:
    now = time.time()
    if not refresh and CACHE["data"] is not None and now - CACHE["at"] < CACHE_TTL:
        return CACHE["data"]
    data = agent.get_cards()
    CACHE.update({"at": now, "data": data})
    return data


class Handler(BaseHTTPRequestHandler):
    def log_message(self, fmt, *args):  # quieter logs
        print(f"[server] {self.address_string()} {fmt % args}")

    def _send(self, code: int, body: bytes, content_type: str):
        self.send_response(code)
        self.send_header("Content-Type", content_type)
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)

    def do_GET(self):
        parsed = urlparse(self.path)
        path = parsed.path
        qs = parse_qs(parsed.query)
        try:
            if path in ("/", "/index.html"):
                html = (ROOT / "static" / "index.html").read_bytes()
                self._send(200, html, "text/html; charset=utf-8")
            elif path == "/api/cards":
                payload = get_payload(refresh=qs.get("refresh", ["0"])[0] == "1")
                self._send(200, json.dumps(payload).encode(), "application/json")
            elif path == "/api/health":
                payload = get_payload()
                body = {"ok": True, "mode": payload["meta"]["mode"],
                        "cards": len(payload["cards"]),
                        "generated_at": payload["meta"]["generated_at"]}
                self._send(200, json.dumps(body).encode(), "application/json")
            else:
                self._send(404, b'{"error":"not found"}', "application/json")
        except Exception as e:  # never crash the demo
            self._send(500, json.dumps({"error": str(e)}).encode(), "application/json")


def main():
    port = int(os.environ.get("PORT", "8787"))
    payload = get_payload()
    mode = payload["meta"]["mode"]
    print(f"LongTail Evidence Agent — mode={mode}, cards={len(payload['cards'])}")
    if payload["meta"].get("notice"):
        print(f"Notice: {payload['meta']['notice']}")
    print(f"Dashboard: http://localhost:{port}/  (API: /api/cards)")
    ThreadingHTTPServer(("0.0.0.0", port), Handler).serve_forever()


if __name__ == "__main__":
    main()
