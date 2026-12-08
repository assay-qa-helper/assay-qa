"""The local web UI server: HTTP, login protection and static files (the JSON routes live in assay.ui.api).

Protection, because the UI can approve tests and confirm knowledge and no agent may do that through it:
- it binds 127.0.0.1 only;
- every request needs a Host header of exactly 127.0.0.1:<port> or localhost:<port> (against DNS rebinding);
- the browser logs in once with a one-time key from the URL fragment (`/login#<key>`); the key lives only in memory,
  is spent on first use and expires; it is never printed, logged or written to a file;
- the session cookie is HttpOnly, SameSite=Strict, Path=/ and lives only in memory;
- /api/ needs the session cookie; writes also need an Origin equal to the request's own origin and `X-Assay: 1`;
- there is no other credential: `assay ui` hands the server its first login key on stdin at start, and
  `GET /instance` returns only a random instance id (it grants nothing) so `assay ui` can tell its own server from
  an unrelated process before signalling a recorded pid.

Run detached as `python -m assay.ui.server [--port N]`: the one-time login key is read from stdin (never argv, env,
files or logs), `<port> <instance id>` is printed on stdout, then the server runs until it is signalled.
"""
from __future__ import annotations

import argparse
import base64
import hashlib
import hmac
import json
import os
import re
import secrets
import sys
import threading
import time
import traceback
from datetime import datetime
from http.cookies import CookieError, SimpleCookie
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from importlib import resources
from pathlib import Path
from typing import Any, Callable
from urllib.parse import urlsplit
from uuid import UUID

from assay.errors import QAError
from assay.ui import api

BIND = "127.0.0.1"
KEY_TTL_SECONDS = 600
SESSION_IDLE_SECONDS = 8 * 3600  # a session unused this long is forgotten; the person runs assay ui again
MEDIA_TYPE = re.compile(r"[\w.+-]+/[\w.+-]+(; charset=utf-8)?", re.ASCII)
_now = time.monotonic
MAX_BODY = 1 << 20
_SEGMENT_OK = re.compile(r"[A-Za-z0-9_][A-Za-z0-9_.-]*\Z")
CONTENT_TYPES = {".html": "text/html; charset=utf-8", ".js": "text/javascript; charset=utf-8",
                 ".mjs": "text/javascript; charset=utf-8", ".css": "text/css; charset=utf-8",
                 ".json": "application/json", ".svg": "image/svg+xml", ".png": "image/png", ".ico": "image/x-icon",
                 ".txt": "text/plain; charset=utf-8", ".woff2": "font/woff2"}
PAGE_CSP = ("default-src 'self'; script-src 'self'; style-src 'self' 'unsafe-inline'; img-src 'self' data: blob:; "
            "media-src 'self'; connect-src 'self'; frame-ancestors 'none'; base-uri 'none'; form-action 'none'")
# Evidence is written by agents, so it is shown sandboxed (no scripts, an opaque origin) and only harmless types
# are shown inline; anything else downloads.
PAGE_HTML_CSP = "sandbox; default-src 'none'; img-src data:; style-src 'unsafe-inline'"
PAGE_HTML_BANNER = (b'<p style="margin:0;padding:8px 12px;background:#fff8e1;color:#333;border-bottom:1px solid #e0c97a;'
                    b'font:13px sans-serif">Saved page HTML, redacted by Assay. Scripts are off; external styles and '
                    b'images do not load.</p>')
EVIDENCE_CSP = "sandbox; default-src 'none'; img-src 'self' data:; media-src 'self'; style-src 'unsafe-inline'"
INLINE_EVIDENCE = ("image/png", "image/jpeg", "image/gif", "image/webp", "video/", "audio/", "text/plain",
                   "application/json")

LOGIN_SCRIPT = """(function () {
  var key = location.hash.slice(1);
  history.replaceState(null, "", location.pathname + location.search);
  var msg = document.getElementById("msg");
  var project = new URLSearchParams(location.search).get("project");
  var dest = "/" + (project && /^[A-Za-z0-9_-]+$/.test(project) ? "#/p/" + project + "/tests" : "");
  if (!key) { msg.textContent = "No login key in this link. Run assay ui again."; return; }
  fetch("/login", {method: "POST", credentials: "same-origin",
                   headers: {"Content-Type": "application/json", "X-Assay": "1"},
                   body: JSON.stringify({key: key})})
    .then(function (r) {
      if (r.status === 204) { location.replace(dest); return; }
      msg.textContent = "This login link was already used or has expired. Run assay ui again.";
    })
    .catch(function () { msg.textContent = "Assay UI stopped. Run assay ui again."; });
})();"""
LOGIN_PAGE = ("<!doctype html><html lang=\"en\"><head><meta charset=\"utf-8\"><title>Assay</title>"
              "<meta name=\"viewport\" content=\"width=device-width, initial-scale=1\"></head>"
              "<body style=\"font-family: system-ui, sans-serif; margin: 2rem\"><p id=\"msg\">Signing in…</p>"
              f"<script>{LOGIN_SCRIPT}</script></body></html>").encode()
LOGIN_CSP = ("default-src 'none'; connect-src 'self'; style-src 'unsafe-inline'; frame-ancestors 'none'; "
             "base-uri 'none'; form-action 'none'; script-src 'sha256-"
             + base64.b64encode(hashlib.sha256(LOGIN_SCRIPT.encode()).digest()).decode() + "'")


def _json_default(v: Any):
    if isinstance(v, datetime):
        return v.isoformat()
    if isinstance(v, (UUID, Path)):
        return str(v)
    raise TypeError(f"not JSON serialisable: {type(v).__name__}")


class _LocalHTTPServer(ThreadingHTTPServer):
    """No reverse lookup of the bound address: HTTPServer.server_bind calls socket.getfqdn, which can take
    30 s or more on some macOS hosts, and the UI never uses the name."""

    def server_bind(self):
        import socketserver

        socketserver.TCPServer.server_bind(self)
        host, port = self.server_address[:2]
        self.server_name, self.server_port = host, port


class UIServer:
    def __init__(self, service_factory: Callable[[], Any], port: int = 0):
        self._service_factory = service_factory
        self._service = None
        self._port = port
        self.instance = secrets.token_hex(16)
        self._keys: dict[str, float] = {}
        self._sessions: dict[str, float] = {}
        self._lock = threading.Lock()
        self._httpd: ThreadingHTTPServer | None = None
        self._thread: threading.Thread | None = None
        self.stopped = threading.Event()

    # ---- lifecycle ----

    @property
    def port(self) -> int:
        return self._httpd.server_address[1] if self._httpd else self._port

    @property
    def cookie_name(self) -> str:
        return f"assay_{self.port}"

    def start(self) -> int:
        ui = self

        class Handler(_Handler):
            server_ui = ui

        self._httpd = _LocalHTTPServer((BIND, self._port), Handler)
        self._httpd.daemon_threads = True
        self._thread = threading.Thread(target=self._httpd.serve_forever, name="assay-ui", daemon=True)
        self._thread.start()
        return self.port

    def stop(self) -> None:
        if self._httpd is not None:
            self._httpd.shutdown()
            self._httpd.server_close()
        self.stopped.set()

    def service(self):
        with self._lock:
            if self._service is None:  # a failure is not cached: the next request tries again
                self._service = self._service_factory()
            return self._service

    # ---- secrets ----

    def new_login_key(self) -> str:
        key = secrets.token_urlsafe(32)
        self.add_login_key(key)
        return key

    def add_login_key(self, key: str) -> None:
        """Register a one-time key minted elsewhere (`assay ui` passes it on stdin at start)."""
        if len(key) < 32:
            raise ValueError("a login key needs at least 32 characters")
        now = _now()
        with self._lock:
            self._keys = {k: t for k, t in self._keys.items() if now - t < KEY_TTL_SECONDS}
            self._keys[key] = now

    def _spend_key(self, key: str) -> bool:
        now = _now()
        with self._lock:
            match = next((k for k in list(self._keys) if hmac.compare_digest(k.encode(), key.encode())), None)
            if match is None:
                return False
            issued = self._keys.pop(match)
            return now - issued < KEY_TTL_SECONDS

    def _new_session(self) -> str:
        token = secrets.token_urlsafe(32)
        with self._lock:
            self._sessions[token] = _now()
        return token

    def _has_session(self, token: str) -> bool:
        """A known session used within SESSION_IDLE_SECONDS; using it keeps it alive."""
        now = _now()
        with self._lock:
            for stale in [t for t, seen in self._sessions.items() if now - seen >= SESSION_IDLE_SECONDS]:
                del self._sessions[stale]
            match = next((t for t in list(self._sessions) if hmac.compare_digest(t.encode(), token.encode())), None)
            if match is None:
                return False
            self._sessions[match] = max(self._sessions[match], now)
            return True



class _Error(Exception):
    def __init__(self, status: int, code: str, message: str):
        super().__init__(message)
        self.status, self.code, self.message = status, code, message


_RANGE = re.compile(r"bytes=(\d*)-(\d*)")


def _byte_range(header: str | None, size: int):
    """One `bytes=a-b`, `a-` or `-n` range: (first, last, size), "unsatisfiable", or None (serve it all).
    Several ranges and other units are ignored (the whole file is served)."""
    m = _RANGE.fullmatch((header or "").strip())
    if not m or (not m[1] and not m[2]):
        return None
    if not m[1]:  # the last n bytes
        n = int(m[2])
        return "unsatisfiable" if n == 0 or size == 0 else (max(size - n, 0), size - 1, size)
    first = int(m[1])
    last = min(int(m[2]), size - 1) if m[2] else size - 1
    return "unsatisfiable" if first >= size or last < first else (first, last, size)


class _Handler(BaseHTTPRequestHandler):
    server_ui: UIServer
    server_version = "Assay"
    sys_version = ""

    def log_message(self, format, *args):  # noqa: A002 - never log requests (no URLs, no bodies)
        pass

    # ---- responses ----

    def _headers(self, status: int, content_type: str, length: int, extra: dict | None = None):
        self.send_response(status)
        self.send_header("Content-Type", content_type)
        self.send_header("Content-Length", str(length))
        self.send_header("Cache-Control", "no-store")
        self.send_header("X-Content-Type-Options", "nosniff")
        self.send_header("X-Frame-Options", "DENY")
        self.send_header("Referrer-Policy", "no-referrer")
        self.send_header("Cross-Origin-Resource-Policy", "same-origin")
        for k, v in (extra or {}).items():
            self.send_header(k, v)
        self.end_headers()

    def _send(self, status: int, body: bytes, content_type: str, extra: dict | None = None):
        self._headers(status, content_type, len(body), extra)
        if self.command != "HEAD":
            self.wfile.write(body)

    def _json(self, status: int, obj: dict):
        self._send(status, json.dumps(obj, ensure_ascii=False, default=_json_default).encode(), "application/json")

    def _error(self, status: int, code: str, message: str):
        self._json(status, {"ok": False, "error": {"code": code, "message": message}})

    # ---- methods ----

    def do_GET(self):
        self._dispatch()

    def do_POST(self):
        self._dispatch()

    def _not_allowed(self):
        self._error(405, "method_not_allowed", "only GET and POST are served")

    do_PUT = do_DELETE = do_PATCH = do_OPTIONS = do_HEAD = _not_allowed

    # ---- checks ----

    def _host(self) -> str:
        """The request's Host, which must name this server on the loopback address."""
        hosts = self.headers.get_all("Host") or []
        port = self.server_ui.port
        if len(hosts) != 1 or hosts[0].lower() not in (f"127.0.0.1:{port}", f"localhost:{port}"):
            raise _Error(403, "forbidden", "wrong Host for the Assay UI")
        return hosts[0].lower()

    def _same_origin(self, host: str) -> None:
        origins = self.headers.get_all("Origin") or []
        if len(origins) != 1 or origins[0].lower() != f"http://{host}":
            raise _Error(403, "forbidden", "a write needs this page's Origin")

    def _session(self) -> None:
        try:
            jar = SimpleCookie(self.headers.get("Cookie") or "")
        except CookieError:
            jar = SimpleCookie()
        morsel = jar.get(self.server_ui.cookie_name)
        if morsel is None or not self.server_ui._has_session(morsel.value):
            raise _Error(401, "unauthorized", "not signed in; run assay ui to open a new login link")

    def _body(self) -> dict:
        if self.headers.get("Transfer-Encoding"):
            raise _Error(411, "invalid", "send a Content-Length")
        raw_len = self.headers.get("Content-Length") or "0"
        if not re.fullmatch(r"\d{1,8}", raw_len, re.ASCII):
            raise _Error(400, "invalid", "Content-Length must be a number")
        if int(raw_len) > MAX_BODY:
            raise _Error(413, "invalid", "request body too large")
        raw = self.rfile.read(int(raw_len)) if int(raw_len) else b""
        if not raw:
            return {}
        try:
            body = json.loads(raw)
        except (ValueError, UnicodeDecodeError):
            raise _Error(400, "invalid", "the request body is not JSON") from None
        if not isinstance(body, dict):
            raise _Error(400, "invalid", "the request body must be a JSON object")
        return body

    # ---- routing ----

    def _dispatch(self):
        try:
            if not self.path.startswith("/"):
                raise _Error(404, "not_found", "not found")
            parts = urlsplit(self.path)
            path, method = parts.path, self.command
            host = self._host()
            if path.startswith("/api/"):
                self._session()
                body = None
                if method == "POST":
                    self._same_origin(host)
                    if self.headers.get_all("X-Assay") != ["1"]:
                        raise _Error(403, "forbidden", "a write needs the X-Assay: 1 header")
                    body = self._body()
                self._api(method, path, parts.query, body)
            elif method == "GET" and path == "/":
                self._static(["index.html"])
            elif method == "GET" and path.startswith("/static/"):
                self._static(path[len("/static/"):].split("/"))
            elif method == "GET" and path == "/login":
                self._send(200, LOGIN_PAGE, "text/html; charset=utf-8", {"Content-Security-Policy": LOGIN_CSP})
            elif method == "POST" and path == "/login":
                self._login(host)
            elif method == "GET" and path == "/instance":
                self._json(200, {"ok": True, "instance": self.server_ui.instance})
            else:
                raise _Error(404, "not_found", "not found")
        except _Error as exc:
            self._error(exc.status, exc.code, exc.message)
        except QAError as exc:
            self._json(api.http_status(exc), {"ok": False, "error": exc.to_dict()})
        except (BrokenPipeError, ConnectionResetError):
            pass
        except Exception as exc:  # never leak internals to the page; the detail goes to the server's stderr
            traceback.print_exc(file=sys.stderr)
            try:
                self._error(500, "error", f"internal error ({type(exc).__name__})")
            except OSError:
                pass

    def _api(self, method: str, path: str, query: str, body: dict | None):
        result = api.handle(self.server_ui.service, method, path, query, body)
        if isinstance(result, api.File) and result.page_html:
            self._send(200, PAGE_HTML_BANNER + result.path.read_bytes(), "text/html; charset=utf-8",
                       {"Content-Security-Policy": PAGE_HTML_CSP})
            return
        if isinstance(result, api.File):
            media = result.media_type if MEDIA_TYPE.fullmatch(result.media_type or "") else "application/octet-stream"
            extra = {"Content-Security-Policy": EVIDENCE_CSP}
            if result.filename:
                name = re.sub(r"[^A-Za-z0-9._-]", "_", result.filename)
                extra["Content-Disposition"] = f'attachment; filename="{name}"'
            elif not media.startswith(INLINE_EVIDENCE):
                extra["Content-Disposition"] = "attachment"
            data = result.body if result.body is not None else result.path.read_bytes()
            extra["Accept-Ranges"] = "bytes"
            status, window = 200, _byte_range(self.headers.get("Range"), len(data))
            if window == "unsatisfiable":
                extra["Content-Range"] = f"bytes */{len(data)}"
                self._send(416, b"", media, extra)
                return
            if window:
                status, data = 206, data[window[0]:window[1] + 1]
                extra["Content-Range"] = f"bytes {window[0]}-{window[1]}/{window[2]}"
            self._send(status, data, media, extra)
            return
        self._json(200, {"ok": True, **result})

    def _static(self, segments: list[str]):
        if not segments or not all(_SEGMENT_OK.match(s) for s in segments):
            raise _Error(404, "not_found", "not found")
        root = resources.files("assay.ui").joinpath("static")
        target = root.joinpath(*segments)
        if isinstance(target, Path):  # an installed package on disk: refuse anything that resolves outside it
            base = Path(str(root)).resolve()
            if base not in target.resolve().parents:
                raise _Error(404, "not_found", "not found")
        if not target.is_file():
            raise _Error(404, "not_found", "not found")
        suffix = os.path.splitext(segments[-1])[1].lower()
        extra = {"Content-Security-Policy": PAGE_CSP} if suffix == ".html" else None
        self._send(200, target.read_bytes(), CONTENT_TYPES.get(suffix, "application/octet-stream"), extra)

    def _login(self, host: str):
        self._same_origin(host)
        key = self._body().get("key")
        if not isinstance(key, str) or not key or not self.server_ui._spend_key(key):
            raise _Error(403, "forbidden", "this login link was already used or has expired; run assay ui again")
        token = self.server_ui._new_session()
        cookie = f"{self.server_ui.cookie_name}={token}; HttpOnly; SameSite=Strict; Path=/"
        self._headers(204, "text/plain", 0, {"Set-Cookie": cookie})


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(prog="python -m assay.ui.server")
    parser.add_argument("--port", type=int, default=0)
    args = parser.parse_args(argv)
    key = sys.stdin.readline().strip()
    sys.stdin.close()

    def service():
        from assay import config
        from assay.backend import get_backend

        return get_backend(config.load())

    srv = UIServer(service, args.port)
    try:
        srv.add_login_key(key)
    except ValueError:
        sys.stderr.write("assay ui server: no login key on stdin\n")
        return 2
    del key
    port = srv.start()
    sys.stdout.write(f"{port} {srv.instance}\n")
    sys.stdout.flush()
    devnull = os.open(os.devnull, os.O_WRONLY)
    os.dup2(devnull, 1)  # assay ui stops reading; nothing more goes to its pipe
    srv.stopped.wait()
    return 0


if __name__ == "__main__":
    sys.exit(main())
