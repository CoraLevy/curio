"""Local web server: static UI plus a tiny JSON API for the feed."""
from __future__ import annotations

import json
import webbrowser
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

from . import rank, store

WEB = Path(__file__).resolve().parent.parent / "web"
TYPES = {".html": "text/html; charset=utf-8", ".css": "text/css; charset=utf-8",
         ".js": "application/javascript; charset=utf-8", ".json": "application/json; charset=utf-8",
         ".svg": "image/svg+xml", ".ico": "image/x-icon"}


class Handler(BaseHTTPRequestHandler):
    server_version = "curio"

    def log_message(self, fmt, *args):  # quieter console
        pass

    def _send(self, code: int, body: bytes, ctype: str) -> None:
        self.send_response(code)
        self.send_header("Content-Type", ctype)
        self.send_header("Content-Length", str(len(body)))
        self.send_header("Cache-Control", "no-store")
        self.end_headers()
        self.wfile.write(body)

    def _json(self, payload, code: int = 200) -> None:
        self._send(code, json.dumps(payload, ensure_ascii=False).encode(), TYPES[".json"])

    def do_GET(self) -> None:
        path = self.path.split("?", 1)[0]
        if path == "/api/feed":
            pool = store.pool()
            cfg = store.config()
            interests = store.interests()
            feed = rank.build_feed(pool.get("candidates", []), cfg, interests, muted=store.muted())
            return self._json(
                {
                    "built_at": pool.get("built_at"),
                    "raw_count": pool.get("raw_count", 0),
                    "pool_size": len(pool.get("candidates", [])),
                    "sources": pool.get("sources", []),
                    "items": feed,
                    "interests": interests,
                    "topics": cfg.get("topics", {}),
                    "channels": store.channels(),
                }
            )
        if path == "/api/interests":
            return self._json(store.interests())

        rel = "index.html" if path in ("/", "") else path.lstrip("/")
        target = (WEB / rel).resolve()
        if not str(target).startswith(str(WEB.resolve())) or not target.is_file():
            return self._send(404, b"not found", "text/plain; charset=utf-8")
        self._send(200, target.read_bytes(), TYPES.get(target.suffix, "application/octet-stream"))

    def do_POST(self) -> None:
        if self.path.split("?", 1)[0] != "/api/event":
            return self._send(404, b"not found", "text/plain; charset=utf-8")
        length = int(self.headers.get("Content-Length") or 0)
        try:
            event = json.loads(self.rfile.read(length) or b"{}")
        except json.JSONDecodeError:
            return self._json({"error": "bad json"}, 400)
        return self._json(store.record_event(event))


def _lan_ip() -> str:
    import socket

    s = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
    try:
        s.connect(("10.255.255.255", 1))   # no packet is sent; this just picks the route
        return s.getsockname()[0]
    except OSError:
        return "127.0.0.1"
    finally:
        s.close()


def run(port: int = 8731, open_browser: bool = True, host: str = "127.0.0.1") -> None:
    url = f"http://127.0.0.1:{port}/"
    print(f"Curio on {url}  (Ctrl+C to stop)")
    if host == "0.0.0.0":
        print(f"From your phone on the same Wi-Fi:  http://{_lan_ip()}:{port}/")
    if open_browser:
        try:
            webbrowser.open(url)
        except Exception:
            pass
    ThreadingHTTPServer((host, port), Handler).serve_forever()
