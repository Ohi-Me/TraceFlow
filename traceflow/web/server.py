"""A small JSON API + static UI on the standard library's HTTP server.

No framework and no build step, so ``python -m traceflow serve`` works on any
machine with Python 3.10+.  Tracker access is serialised with a lock (SQLite
connections are not meant to be shared by concurrent writers).
"""

from __future__ import annotations

import json
import mimetypes
import os
import re
import threading
from collections import Counter
from http import HTTPStatus
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from urllib.parse import parse_qs, unquote, urlparse

from ..cli import DATA_DIR, ensure_sample_data
from ..tracker import AlreadyProcessed, Tracker

STATIC_DIR = os.path.join(os.path.dirname(os.path.abspath(__file__)), "static")
MAX_UPLOAD_BYTES = 200 * 1024 * 1024


class App:
    def __init__(self, state_path: str):
        self.tracker = Tracker(state_path)
        self.lock = threading.Lock()

    def state(self) -> dict:
        files = self.tracker.files()
        latest = files[-1] if files else None
        summary = None
        if latest:
            reasons: Counter[str] = Counter()
            for row in self.tracker.rejected(latest["seq"], "invalid", limit=100000):
                for reason in row["reasons"].split("; "):
                    reasons[reason.split(": ")[0].split(" (")[0]] += 1
            summary = {**latest, "invalid_reasons": dict(reasons.most_common())}
        has_samples = os.path.exists(os.path.join(DATA_DIR, "sample-data.zip"))
        samples = [{"week": n, "name": f"reports-week{n}.txt"} for n in range(1, 5)] if has_samples else []
        return {"files": files, "latest": summary, "samples": samples}


def _json(handler: BaseHTTPRequestHandler, payload, status: int = 200) -> None:
    body = json.dumps(payload).encode("utf-8")
    handler.send_response(status)
    handler.send_header("Content-Type", "application/json; charset=utf-8")
    handler.send_header("Content-Length", str(len(body)))
    handler.send_header("Cache-Control", "no-store")
    handler.end_headers()
    handler.wfile.write(body)


def make_handler(app: App):
    class Handler(BaseHTTPRequestHandler):
        server_version = "traceflow"

        def log_message(self, fmt, *args):  # quiet unless asked
            if os.environ.get("TRACEFLOW_HTTP_LOG"):
                super().log_message(fmt, *args)

        def do_GET(self):  # noqa: N802
            url = urlparse(self.path)
            query = {k: v[-1] for k, v in parse_qs(url.query).items()}
            path = url.path
            try:
                if path == "/api/state":
                    with app.lock:
                        return _json(self, app.state())
                if path == "/api/issues":
                    with app.lock:
                        return _json(self, app.tracker.issues())
                match = re.fullmatch(r"/api/issues/([^/]+)", path)
                if match:
                    with app.lock:
                        issue = app.tracker.issue(unquote(match.group(1)))
                    return _json(self, issue) if issue else _json(self, {"error": "not found"}, 404)
                match = re.fullmatch(r"/api/issues/([^/]+)/reports", path)
                if match:
                    offset = max(0, int(query.get("offset", 0)))
                    limit = min(500, max(1, int(query.get("limit", 50))))
                    with app.lock:
                        page = app.tracker.reports(unquote(match.group(1)), offset, limit, query.get("q", ""))
                    return _json(self, page)
                match = re.fullmatch(r"/api/reports/([^/]+)", path)
                if match:
                    with app.lock:
                        report = app.tracker.report(unquote(match.group(1)))
                    return _json(self, report) if report else _json(self, {"error": "not found"}, 404)
                match = re.fullmatch(r"/api/files/(\d+)/rejected", path)
                if match:
                    with app.lock:
                        rows = app.tracker.rejected(int(match.group(1)), query.get("kind") or None, limit=500)
                    return _json(self, rows)
                if path == "/healthz":
                    return _json(self, {"ok": True})
                return self._static(path)
            except ValueError as exc:
                return _json(self, {"error": str(exc)}, 400)
            except Exception as exc:  # never take the server down
                return _json(self, {"error": f"internal error: {exc}"}, 500)

        def do_POST(self):  # noqa: N802
            url = urlparse(self.path)
            query = {k: v[-1] for k, v in parse_qs(url.query).items()}
            force = query.get("force") == "1"
            try:
                if url.path == "/api/ingest":
                    length = int(self.headers.get("Content-Length", 0))
                    if length <= 0:
                        return _json(self, {"error": "empty upload"}, 400)
                    if length > MAX_UPLOAD_BYTES:
                        return _json(self, {"error": "file too large"}, 413)
                    text = self.rfile.read(length).decode("utf-8", errors="replace")
                    name = os.path.basename(query.get("name") or "upload.txt")
                    return self._ingest(lambda: app.tracker.ingest_text(name, text, force=force))
                if url.path == "/api/ingest-sample":
                    week = int(query.get("week", 0))
                    if week not in (1, 2, 3, 4):
                        return _json(self, {"error": "week must be 1-4"}, 400)
                    path = ensure_sample_data()[week - 1]
                    return self._ingest(lambda: app.tracker.ingest_path(path, force=force))
                if url.path == "/api/reset":
                    with app.lock:
                        app.tracker.reset()
                        return _json(self, app.state())
                return _json(self, {"error": "not found"}, 404)
            except ValueError as exc:
                return _json(self, {"error": str(exc)}, 400)
            except Exception as exc:
                return _json(self, {"error": f"internal error: {exc}"}, 500)

        def _ingest(self, run):
            with app.lock:
                try:
                    result = run()
                except AlreadyProcessed as exc:
                    return _json(self, {"error": str(exc), "already_processed": True}, 409)
                return _json(self, {"result": result.to_dict(), "state": app.state()})

        def _static(self, path: str):
            if path in ("", "/"):
                path = "/index.html"
            target = os.path.normpath(os.path.join(STATIC_DIR, path.lstrip("/")))
            if not target.startswith(STATIC_DIR) or not os.path.isfile(target):
                target = os.path.join(STATIC_DIR, "index.html")  # single-page app fallback
            with open(target, "rb") as handle:
                body = handle.read()
            ctype = mimetypes.guess_type(target)[0] or "application/octet-stream"
            if ctype.startswith("text/") or ctype == "application/javascript":
                ctype += "; charset=utf-8"
            self.send_response(HTTPStatus.OK)
            self.send_header("Content-Type", ctype)
            self.send_header("Content-Length", str(len(body)))
            self.send_header("Cache-Control", "no-cache")
            self.end_headers()
            self.wfile.write(body)

    return Handler


def serve(state_path: str, host: str = "127.0.0.1", port: int = 8000) -> None:
    mimetypes.add_type("application/javascript", ".js")
    mimetypes.add_type("text/css", ".css")
    mimetypes.add_type("image/svg+xml", ".svg")
    app = App(state_path)
    httpd = ThreadingHTTPServer((host, port), make_handler(app))
    shown = "localhost" if host in ("0.0.0.0", "127.0.0.1") else host
    print(f"TraceFlow UI on http://{shown}:{port}  (state: {state_path}; Ctrl+C to stop)", flush=True)
    try:
        httpd.serve_forever()
    except KeyboardInterrupt:
        pass
    finally:
        httpd.server_close()
        app.tracker.close()
