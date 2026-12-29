#!/usr/bin/env python3
from __future__ import annotations

import datetime as dt
import hashlib
import ipaddress
import json
import os
import re
import secrets
import sys
import threading
import time
from collections import defaultdict, deque
from http import HTTPStatus
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from typing import Any, Mapping

HERE = Path(__file__).resolve().parent
if str(HERE) not in sys.path:
    sys.path.insert(0, str(HERE))

import amend_store as store
import statement_rules as rules

FILES = {
    "/app.css": ("app.css", "text/css; charset=utf-8"),
    "/app.js": ("app.js", "application/javascript; charset=utf-8"),
    "/bugs.js": ("bugs.js", "application/javascript; charset=utf-8"),
    "/page-picture.js": ("page-picture.js", "application/javascript; charset=utf-8"),
    "/statement.js": ("statement.js", "application/javascript; charset=utf-8"),
    "/faq.js": ("faq.js", "application/javascript; charset=utf-8"),
    "/faq.json": ("faq.json", "application/json; charset=utf-8"),
    "/favicon.svg": ("favicon.svg", "image/svg+xml"),
    "/faq": ("faq.html", "text/html; charset=utf-8"),
    "/faq-page.js": ("faq-page.js", "application/javascript; charset=utf-8"),
    "/tob": ("tob.html", "text/html; charset=utf-8"),
    "/pp": ("pp.html", "text/html; charset=utf-8"),
    "/ascend.js": ("ascend.js", "application/javascript; charset=utf-8"),
}
PAGE = "index.html"
SECURITY_HEADERS = {
    "Content-Security-Policy": "default-src 'none'; script-src 'self'; style-src 'self'; connect-src 'self'; img-src 'self' data:; base-uri 'none'; form-action 'none'; frame-ancestors 'none'",
    "Strict-Transport-Security": "max-age=31536000",
    "X-Content-Type-Options": "nosniff",
    "Referrer-Policy": "no-referrer",
    "X-Robots-Tag": "noindex, nofollow, noarchive",
    "Cross-Origin-Resource-Policy": "same-origin",
    "Cross-Origin-Opener-Policy": "same-origin",
    "Permissions-Policy": "camera=(), microphone=(), geolocation=()",
    "Cache-Control": "no-store",
}
BUILD_HEADER = "X-Build-Id"
REFUSAL = b"This link is not available. Please contact us."
BODY_MAX = 192 * 1024
LIMITS = {"view": (120, 600), "refused": (30, 600), "submit": (10, 3600), "event": (400, 600), "report": (5, 3600)}
EVENT_BODY_MAX = 256
POST_ROUTES = ("submit", "event", "report")
REPORT_BODY_MAX = 4 * 1024 * 1024
REPORT_SLOTS = threading.BoundedSemaphore(2)

LOOPBACK_PROXY_HEADER = "Cf-Connecting-Ip"
HITS_KEYS_MAX = 50_000
MAX_CONNECTIONS = 64
SOCKET_TIMEOUT = 15


def build_id() -> str:
    digest = hashlib.sha256()
    for name in sorted({PAGE, *(f[0] for f in FILES.values())}):
        digest.update(name.encode() + b"\0" + (HERE / name).read_bytes() + b"\0")
    return digest.hexdigest()[:12]


class Limiter:

    def __init__(self) -> None:
        self._key = secrets.token_bytes(16)
        self._hits: dict[tuple[str, str], deque[float]] = defaultdict(deque)
        self._lock = threading.Lock()

    def _who(self, address: str) -> str:
        try:
            ip = ipaddress.ip_address(address)
            if ip.version == 6:
                address = str(ipaddress.ip_network((ip, 64), strict=False))
        except ValueError:
            pass
        return hashlib.blake2b(address.encode(), key=self._key, digest_size=8).hexdigest()

    def over(self, kind: str, address: str) -> bool:
        limit, window = LIMITS[kind]
        now = time.monotonic()
        key = (kind, self._who(address))
        with self._lock:
            hits = self._hits.get(key)
            if hits is None:
                return False
            while hits and now - hits[0] > window:
                hits.popleft()
            if not hits:
                del self._hits[key]
                return False
            return len(hits) >= limit

    def hit(self, kind: str, address: str) -> None:
        with self._lock:
            if len(self._hits) >= HITS_KEYS_MAX:
                self._hits.clear()
            self._hits[(kind, self._who(address))].append(time.monotonic())


class Config:
    def __init__(self, env: Mapping[str, str]):
        self.store = Path(env.get("AMEND_BOARD_STORE", ""))
        self.host = env.get("AMEND_BOARD_HOST", "127.0.0.1")
        self.port = int(env.get("AMEND_BOARD_PORT", "8742"))

    def check(self) -> None:
        if not str(self.store) or str(self.store) == ".":
            raise SystemExit("Set AMEND_BOARD_STORE to the store file.")
        ip = ipaddress.ip_address(self.host)
        tailnet = ip.version == 4 and ip.packed[0] == 100 and 64 <= ip.packed[1] <= 127
        if not (ip.is_loopback or tailnet):
            raise SystemExit("AMEND_BOARD_HOST must be a loopback or tailnet address; the public side is the tunnel.")


def _london(now_utc: Any) -> tuple[str, str]:
    try:
        from zoneinfo import ZoneInfo

        local = now_utc.astimezone(ZoneInfo("Europe/London"))
    except Exception:
        local = now_utc
    return local.strftime("%Y-%m-%d"), local.strftime("%H:%M")


def _token_from(path: str, prefix: str, suffix: str = "") -> str | None:
    if not (path.startswith(prefix) and path.endswith(suffix)):
        return None
    middle = path[len(prefix): len(path) - len(suffix) if suffix else None]
    return middle if middle and "/" not in middle else None


def route_of(path: str) -> tuple[str, str]:
    if path == "/healthz":
        return "health", ""
    if path in FILES:
        return "file", ""
    for route, prefix, suffix in (("page", "/s/", ""), ("statement", "/api/s/", "/statement"), ("submit", "/api/s/", "/submit"), ("event", "/api/s/", "/event"), ("report", "/api/s/", "/report"), ("status", "/api/s/", "/status")):
        token = _token_from(path, prefix, suffix)
        if token is not None:
            return route, token
    return "other", ""


class Handler(BaseHTTPRequestHandler):
    server_version = "amend-board"
    sys_version = ""
    protocol_version = "HTTP/1.1"
    timeout = SOCKET_TIMEOUT
    config: Config
    limiter: Limiter
    build: str
    conn_lock: threading.Lock

    def log_message(self, format: str, *args: Any) -> None:
        return

    def send_error(self, code: int, message: str | None = None, explain: str | None = None) -> None:
        self.close_connection = True
        self._send(code, b"Not available.", route="other")

    def _client(self) -> str:
        peer = self.client_address[0]
        try:
            trusted = ipaddress.ip_address(peer).is_loopback
        except ValueError:
            trusted = False
        return (self.headers.get(LOOPBACK_PROXY_HEADER, "").strip() if trusted else "") or peer

    def _send(self, status: int, body: bytes = b"", ctype: str = "text/plain; charset=utf-8", extra: Mapping[str, str] | None = None, route: str = "other") -> None:
        sys.stderr.write(f"{self.command} {route} -> {int(status)}\n")
        self.send_response(status)
        for key, value in {**SECURITY_HEADERS, **(extra or {})}.items():
            self.send_header(key, value)
        self.send_header("Content-Type", ctype)
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        if self.command != "HEAD":
            self.wfile.write(body)

    def _refuse_link(self, route: str) -> None:
        self.limiter.hit("refused", self._client())
        self._send(HTTPStatus.NOT_FOUND, REFUSAL, route=route)

    def _json(self, status: int, payload: Mapping[str, Any], route: str) -> None:
        self._send(status, json.dumps(payload, separators=(",", ":")).encode(), "application/json; charset=utf-8", route=route)

    def _live(self, token: str):
        conn = store.connect(self.config.store)
        try:
            link = store.find_live(conn, token)
        except Exception:
            link = None
        if link is None:
            conn.close()
            return None, None
        return link, conn

    def _dispatch(self) -> None:
        path = self.path.split("?", 1)[0]
        route, token = route_of(path)
        method = self.command
        if method not in ("GET", "HEAD", "POST"):
            return self._send(HTTPStatus.METHOD_NOT_ALLOWED, b"Not allowed.", extra={"Allow": "GET, HEAD, POST"}, route=route)
        if route == "other":
            return self._send(HTTPStatus.NOT_FOUND, b"Not found.", route=route)
        if (route in POST_ROUTES) != (method == "POST"):
            return self._send(HTTPStatus.METHOD_NOT_ALLOWED, b"Not allowed.", extra={"Allow": "POST" if route in POST_ROUTES else "GET, HEAD"}, route=route)
        if route == "health":
            return self._send(HTTPStatus.OK, b"ok", extra={BUILD_HEADER: self.build}, route=route)
        if route == "file":
            name, ctype = FILES[path]
            return self._send(HTTPStatus.OK, (HERE / name).read_bytes(), ctype, route=route)
        address = self._client()
        if self.limiter.over("refused", address) or self.limiter.over(route if route in POST_ROUTES else "view", address):
            return self._send(HTTPStatus.TOO_MANY_REQUESTS, b"Too many requests. Please wait and try again.", extra={"Retry-After": "600"}, route=route)
        if route == "submit":
            return self._submit(token)
        if route == "event":
            return self._event(token, address)
        if route == "report":
            return self._report(token, address)
        link, conn = self._live(token)
        if link is None:
            return self._waiting(token, route, address)
        try:
            self.limiter.hit("view", address)
            store.record_view(conn, link["token_hash"], route)
            link["signing_started"] = store.has_event(conn, link["token_hash"], "sign_open")
        except Exception:
            pass
        finally:
            conn.close()
        if route == "page":
            return self._send(HTTPStatus.OK, (HERE / PAGE).read_bytes(), "text/html; charset=utf-8", {BUILD_HEADER: self.build}, route=route)
        if route == "status":
            return self._json(HTTPStatus.OK, {"phase": "editing"}, route)
        doc = store.clean_doc(link["snapshot"])
        doc["signing_started"] = bool(link.get("signing_started"))
        doc["expires_at"], doc["now"] = link["expires_at"], store.utc_z()
        body = json.dumps(doc, separators=(",", ":")).encode("utf-8")
        return self._send(HTTPStatus.OK, body, "application/json; charset=utf-8", {BUILD_HEADER: self.build}, route=route)

    def _waiting(self, token: str, route: str, address: str) -> None:
        conn = store.connect(self.config.store)
        try:
            received = store.find_received(conn, token)
        except Exception:
            received = None
        finally:
            conn.close()
        if received is None:
            return self._refuse_link(route)
        self.limiter.hit("view", address)
        if route == "page":
            return self._send(HTTPStatus.OK, (HERE / PAGE).read_bytes(), "text/html; charset=utf-8", {BUILD_HEADER: self.build}, route=route)
        return self._json(HTTPStatus.OK, {"phase": "received", **received}, route)

    def _event(self, token: str, address: str) -> None:
        route = "event"
        self.close_connection = True
        link, conn = self._live(token)
        if link is None:
            return self._refuse_link(route)
        try:
            ctype = self.headers.get("Content-Type", "").split(";", 1)[0].strip().lower()
            length_text = self.headers.get("Content-Length", "")
            if ctype != "application/json" or not re.fullmatch(r"[0-9]{1,4}", length_text) or int(length_text) > EVENT_BODY_MAX:
                return self._json(HTTPStatus.BAD_REQUEST, {"ok": False}, route)
            raw = self.rfile.read(int(length_text))
            try:
                body = json.loads(raw.decode("utf-8"))
            except (UnicodeDecodeError, ValueError, RecursionError):
                return self._json(HTTPStatus.BAD_REQUEST, {"ok": False}, route)
            if not isinstance(body, dict) or set(body) - {"e", "n"} or not isinstance(body.get("e"), str):
                return self._json(HTTPStatus.BAD_REQUEST, {"ok": False}, route)
            self.limiter.hit("event", address)
            ok = store.record_event(conn, link["token_hash"], body["e"], body.get("n"))
        except Exception:
            ok = False
        finally:
            conn.close()
        self.close_connection = False
        return self._json(HTTPStatus.OK if ok else HTTPStatus.BAD_REQUEST, {"ok": ok}, route)

    def _report(self, token: str, address: str) -> None:
        route = "report"
        self.close_connection = True
        conn = store.connect(self.config.store)
        try:
            token_hash = store.reportable(conn, token)
        except Exception:
            token_hash = None
        finally:
            conn.close()
        if token_hash is None:
            return self._refuse_link(route)
        ctype = self.headers.get("Content-Type", "").split(";", 1)[0].strip().lower()
        length_text = self.headers.get("Content-Length", "")
        if ctype != "application/json" or not re.fullmatch(r"[0-9]{1,9}", length_text):
            return self._json(HTTPStatus.BAD_REQUEST, {"ok": False}, route)
        length = int(length_text)
        if length > REPORT_BODY_MAX:
            return self._json(HTTPStatus.REQUEST_ENTITY_TOO_LARGE, {"ok": False}, route)
        self.limiter.hit("report", address)
        if not REPORT_SLOTS.acquire(timeout=SOCKET_TIMEOUT):
            return self._json(HTTPStatus.SERVICE_UNAVAILABLE, {"ok": False}, route)
        try:
            raw = self.rfile.read(length)
            if len(raw) != length:
                return self._json(HTTPStatus.BAD_REQUEST, {"ok": False}, route)
            conn = store.connect(self.config.store)
            try:
                ok = store.record_report(conn, token_hash, raw)
            finally:
                conn.close()
        except Exception:
            ok = False
        finally:
            REPORT_SLOTS.release()
        return self._json(HTTPStatus.OK if ok else HTTPStatus.SERVICE_UNAVAILABLE, {"ok": ok}, route)

    def _refuse_submit(self, status: HTTPStatus) -> None:
        self.limiter.hit("refused", self._client())
        return self._json(status, {"ok": False}, "submit")

    def _submit(self, token: str) -> None:
        route = "submit"
        self.close_connection = True
        link, conn = self._live(token)
        if link is None:
            return self._refuse_link(route)
        conn.close()
        address = self._client()
        ctype = self.headers.get("Content-Type", "").split(";", 1)[0].strip().lower()
        length_text = self.headers.get("Content-Length", "")
        if ctype != "application/json" or not re.fullmatch(r"[0-9]{1,7}", length_text):
            return self._refuse_submit(HTTPStatus.BAD_REQUEST)
        length = int(length_text)
        if length > BODY_MAX:
            return self._refuse_submit(HTTPStatus.REQUEST_ENTITY_TOO_LARGE)
        raw = self.rfile.read(length)
        if len(raw) != length:
            return self._refuse_submit(HTTPStatus.BAD_REQUEST)
        try:
            body = json.loads(raw.decode("utf-8"))
        except (UnicodeDecodeError, ValueError, RecursionError):
            return self._refuse_submit(HTTPStatus.BAD_REQUEST)
        try:
            payload = rules.validate_submission(store.clean_doc(link["snapshot"]), body)
        except rules.Refused as exc:
            status = HTTPStatus.UNPROCESSABLE_ENTITY if exc.code == "locked" else HTTPStatus.BAD_REQUEST
            return self._refuse_submit(status)
        now = dt.datetime.now(dt.timezone.utc)
        payload["date"], payload["time"] = _london(now)
        if len(json.dumps(payload, ensure_ascii=False).encode("utf-8")) > store.SUBMISSION_MAX_BYTES:
            return self._json(HTTPStatus.REQUEST_ENTITY_TOO_LARGE, {"ok": False}, route)
        conn = store.connect(self.config.store)
        try:
            ok = store.submit(conn, token, payload, now)
        finally:
            conn.close()
        if not ok:
            return self._refuse_link(route)
        self.limiter.hit("submit", address)
        self.close_connection = False
        return self._json(HTTPStatus.OK, {"ok": True}, route)

    do_GET = do_HEAD = do_POST = do_PUT = do_PATCH = do_DELETE = do_OPTIONS = _dispatch


class BoundedServer(ThreadingHTTPServer):

    daemon_threads = True

    def __init__(self, *args: Any, **kwargs: Any) -> None:
        super().__init__(*args, **kwargs)
        self._slots = threading.BoundedSemaphore(MAX_CONNECTIONS)

    def process_request(self, request: Any, client_address: Any) -> None:
        if not self._slots.acquire(blocking=False):
            return self.shutdown_request(request)
        super().process_request(request, client_address)

    def process_request_thread(self, request: Any, client_address: Any) -> None:
        try:
            super().process_request_thread(request, client_address)
        finally:
            self._slots.release()


def serve(config: Config) -> ThreadingHTTPServer:
    handler = type("BoundHandler", (Handler,), {"config": config, "limiter": Limiter(), "build": build_id()})
    return BoundedServer((config.host, config.port), handler)


def main() -> int:
    config = Config(os.environ)
    config.check()
    conn = store.connect(config.store)
    conn.close()
    httpd = serve(config)
    print(f"amendment board listening on {config.host}:{config.port}", file=sys.stderr)
    try:
        httpd.serve_forever()
    except KeyboardInterrupt:
        pass
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
