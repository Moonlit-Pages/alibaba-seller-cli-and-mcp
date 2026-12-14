"""Dependency-free localhost HTTP server for seller operations."""

from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
import json
import os
from datetime import date
from pathlib import Path
from urllib.parse import parse_qs, unquote, urlsplit

from seller_ops.app import views
from seller_ops.store import COMPANY


SECURITY_HEADERS = {
    "Content-Security-Policy": "default-src 'none'; style-src 'unsafe-inline'; img-src data:; frame-ancestors 'none'",
    "X-Content-Type-Options": "nosniff",
    "Referrer-Policy": "no-referrer",
    "Cache-Control": "no-store",
}


def _root():
    return Path(os.environ.get("SELLER_OPS_HOME", "~/.aliops-ops/seller-ops")).expanduser()


def _companies():
    root = _root()
    if not root.exists():
        return []
    return sorted(item.name for item in root.iterdir() if item.is_dir() and COMPANY.fullmatch(item.name) and (item / "ops.db").is_file())


class Handler(BaseHTTPRequestHandler):
    server_version = "SellerOpsApp/1"

    def log_message(self, format, *args):
        pass

    def _send(self, status, body=b"", content_type="text/plain; charset=utf-8"):
        self.send_response(status)
        self.send_header("Content-Type", content_type)
        self.send_header("Content-Length", str(len(body)))
        for name, value in SECURITY_HEADERS.items():
            self.send_header(name, value)
        self.end_headers()
        if body and self.command != "HEAD":
            self.wfile.write(body)

    def _error(self, status):
        message = "页面不存在" if status == 404 else "不支持的请求方法"
        self._send(status, message.encode("utf-8"), "text/plain; charset=utf-8")

    def do_GET(self):
        host = self.headers.get("Host", "")
        port = self.server.server_address[1]
        if host not in (f"127.0.0.1:{port}", f"localhost:{port}"):
            self._error(404)
            return
        parsed = urlsplit(self.path)
        decoded = unquote(parsed.path)
        if "\\" in decoded or any(piece in (".", "..") for piece in decoded.split("/")):
            self._error(404)
            return
        api = decoded == "/api" or decoded.startswith("/api/")
        path = decoded[4:] if api else decoded
        path = path or "/"
        query = parse_qs(parsed.query)
        kind = None
        data = None
        if path == "/":
            kind = "home"
            data = views.companies(_companies())
        else:
            pieces = [piece for piece in path.split("/") if piece]
            if len(pieces) < 3 or pieces[0] != "c":
                self._error(404)
                return
            company = pieces[1]
            if not COMPANY.fullmatch(company) or company not in _companies():
                self._error(404)
                return
            page = pieces[2]
            if len(pieces) == 3 and page == "setup":
                kind, data = "setup", views.setup(company)
            elif len(pieces) == 3 and page == "channels":
                kind, data = "channels", views.channels(company)
            elif len(pieces) == 3 and page == "flow":
                kind, data = "flow", views.flow(company)
            elif len(pieces) == 3 and page == "board":
                status = query.get("status", [None])[0]
                aliases = {"等待": "waiting", "需要审查": "review", "needs_review": "review", "完成": "complete", "completed": "complete", "等待中": "waiting", "需审核": "review", "已完成": "complete"}
                status = aliases.get(status, status)
                if status not in (None, "waiting", "review", "complete"):
                    self._error(404)
                    return
                kind, data = "board", views.board(company, status, query.get("overdue", ["0"])[0] == "1")
            elif len(pieces) == 4 and page == "case" and pieces[3]:
                kind, data = "case", views.case(company, pieces[3])
                if data is None:
                    self._error(404)
                    return
            elif len(pieces) == 3 and page == "ai":
                kind, data = "ai", views.ai(company)
            elif len(pieces) == 3 and page == "report":
                start = query.get("start", [None])[0]
                end = query.get("end", [None])[0]
                try:
                    if start: date.fromisoformat(start)
                    if end: date.fromisoformat(end)
                except ValueError:
                    self._send(400, b"invalid date")
                    return
                kind, data = "report", views.report(company, start, end)
            else:
                self._error(404)
                return
        if api:
            body = json.dumps(data, ensure_ascii=False, separators=(",", ":")).encode("utf-8")
            self._send(200, body, "application/json; charset=utf-8")
            return
        body = views.html_page(kind, data).encode("utf-8")
        self._send(200, body, "text/html; charset=utf-8")

    def do_POST(self):
        self._error(405)

    do_PUT = do_POST
    do_PATCH = do_POST
    do_DELETE = do_POST

    def do_HEAD(self):
        self.do_GET()

    do_OPTIONS = do_POST


def serve(port=8765):
    """Bind only to loopback, print the selected address, and serve forever."""
    if not 0 <= port <= 65535:
        raise ValueError("port must be between 0 and 65535")
    server = ThreadingHTTPServer(("127.0.0.1", port), Handler)
    address = f"http://127.0.0.1:{server.server_address[1]}"
    print(address, flush=True)
    try:
        server.serve_forever()
    except KeyboardInterrupt:
        pass
    finally:
        server.server_close()
    return 0
