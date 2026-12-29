#!/usr/bin/env python3
from __future__ import annotations

import hashlib
import ipaddress
import json
import os
import secrets
import sys
import threading
import time
from http import HTTPStatus
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from typing import Any, Callable, Mapping

HERE = Path(__file__).resolve().parent
STATIC = HERE / "static"
FILES = {
    "/": ("index.html", "text/html; charset=utf-8"),
    "/index.html": ("index.html", "text/html; charset=utf-8"),
    "/app.css": ("app.css", "text/css; charset=utf-8"),
    "/app.js": ("app.js", "application/javascript; charset=utf-8"),
    "/bugs.js": ("bugs.js", "application/javascript; charset=utf-8"),
    "/page-picture.js": ("page-picture.js", "application/javascript; charset=utf-8"),
    "/favicon.svg": ("favicon.svg", "image/svg+xml"),
}
ROW_KEYS = ("client", "referred", "contacted", "ws", "filed", "badge", "status")
SECURITY_HEADERS = {
    "Content-Security-Policy": "default-src 'none'; script-src 'self'; style-src 'self'; connect-src 'self'; img-src 'self' data:; base-uri 'none'; form-action 'none'; frame-ancestors 'none'",
    "X-Content-Type-Options": "nosniff",
    "Referrer-Policy": "no-referrer",
    "X-Robots-Tag": "noindex, nofollow, noarchive",
    "Cross-Origin-Resource-Policy": "same-origin",
    "Cross-Origin-Opener-Policy": "same-origin",
    "Permissions-Policy": "camera=(), microphone=(), geolocation=()",
    "Cache-Control": "no-store",
}
ACCESS_HEADER = "Cf-Access-Jwt-Assertion"
BUILD_HEADER = "X-Build-Id"
REPORT_BODY_MAX = 4 * 1024 * 1024
REPORTS_WAITING_MAX = 30
REPORT_SLOTS = threading.BoundedSemaphore(2)
DEMO_MODES = ("off", "expired", "update", "offline")


def build_id() -> str:
    digest = hashlib.sha256()
    for path in sorted(FILES):
        name = FILES[path][0]
        digest.update(name.encode() + b"\0" + (STATIC / name).read_bytes() + b"\0")
    return digest.hexdigest()[:12]


class Config:
    def __init__(self, env: Mapping[str, str]):
        self.snapshot = Path(env.get("EXPORT_BOARD_SNAPSHOT", "/var/lib/export-board/snapshot.json"))
        self.reports = env.get("EXPORT_BOARD_REPORTS", "").strip()
        self.team = env.get("EXPORT_BOARD_ACCESS_TEAM_DOMAIN", "").strip().removeprefix("https://").strip("/")
        self.aud = env.get("EXPORT_BOARD_ACCESS_AUD", "").strip()
        self.allowed = {e.strip().lower() for e in env.get("EXPORT_BOARD_ALLOWED_EMAILS", "").split(",") if e.strip()}
        self.insecure = env.get("EXPORT_BOARD_INSECURE_NO_AUTH", "") == "1"
        self.demo = env.get("EXPORT_BOARD_DEMO", "") == "1"
        self.host = env.get("EXPORT_BOARD_HOST", "127.0.0.1")
        self.port = int(env.get("EXPORT_BOARD_PORT", "8741"))

    def check(self) -> None:
        if self.demo and not self.insecure:
            raise SystemExit("EXPORT_BOARD_DEMO is only allowed with the made-up-data preview (EXPORT_BOARD_INSECURE_NO_AUTH=1).")
        if self.insecure:
            ip = ipaddress.ip_address(self.host)
            tailnet = ip.version == 4 and ip.packed[0] == 100 and 64 <= ip.packed[1] <= 127
            if not (ip.is_loopback or tailnet):
                raise SystemExit("EXPORT_BOARD_INSECURE_NO_AUTH is only allowed on a loopback or tailnet address.")
            return
        if not self.team or not self.aud:
            raise SystemExit("Set EXPORT_BOARD_ACCESS_TEAM_DOMAIN and EXPORT_BOARD_ACCESS_AUD: the board is never served without the sign-in check.")


def make_verifier(config: Config) -> Callable[[str], dict[str, Any]]:
    import jwt

    keys = jwt.PyJWKClient(f"https://{config.team}/cdn-cgi/access/certs", cache_keys=True, lifespan=3600)

    def verify(token: str) -> dict[str, Any]:
        key = keys.get_signing_key_from_jwt(token).key
        return jwt.decode(token, key, algorithms=["RS256"], audience=config.aud, issuer=f"https://{config.team}", options={"require": ["exp", "iat", "aud", "iss"]})

    return verify


def authenticate(headers: Mapping[str, str], config: Config, verify: Callable[[str], dict[str, Any]] | None) -> tuple[bool, str]:
    if config.insecure:
        return True, "preview"
    token = headers.get(ACCESS_HEADER, "").strip()
    if not token or verify is None:
        return False, "no sign-in token"
    try:
        claims = verify(token)
    except Exception:
        return False, "sign-in token not valid"
    if config.allowed and str(claims.get("email", "")).strip().lower() not in config.allowed:
        return False, "address not allowed"
    return True, "ok"


def signed_in_address(headers: Mapping[str, str], config: Config, verify: Callable[[str], dict[str, Any]] | None) -> str:
    if config.insecure or verify is None:
        return "preview"
    return str(verify(headers.get(ACCESS_HEADER, "").strip()).get("email", "")).strip().lower()[:200]


def keep_report(folder: Path, who: str, body: bytes) -> bool:
    if sum(1 for _ in folder.glob("*.report")) >= REPORTS_WAITING_MAX:
        return False
    name = f"{int(time.time())}-{secrets.token_hex(8)}"
    part = folder / f".{name}.part"
    part.write_bytes(json.dumps({"who": who}).encode("utf-8") + b"\n" + body)
    part.rename(folder / f"{name}.report")
    return True


def clean_snapshot(raw: Any) -> dict[str, Any]:
    rows = raw.get("rows") if isinstance(raw, dict) else None
    out = []
    for row in rows if isinstance(rows, list) else []:
        if isinstance(row, dict):
            out.append({k: row[k] for k in ROW_KEYS if k in row and isinstance(row[k], (str, int)) and not isinstance(row[k], bool)})
    generated = raw.get("generated_at") if isinstance(raw, dict) else ""
    window = raw.get("window_days") if isinstance(raw, dict) else 30
    return {"generated_at": generated if isinstance(generated, str) else "", "window_days": window if isinstance(window, int) else 30, "rows": out}


def load_snapshot(path: Path) -> dict[str, Any]:
    try:
        return clean_snapshot(json.loads(path.read_text(encoding="utf-8")))
    except (OSError, ValueError):
        return {"generated_at": "", "window_days": 30, "rows": []}


class Handler(BaseHTTPRequestHandler):
    server_version = "export-board"
    sys_version = ""
    config: Config
    verify: Callable[[str], dict[str, Any]] | None
    build: str
    demo_state: dict[str, str]
    timeout = 30

    def log_message(self, format: str, *args: Any) -> None:
        sys.stderr.write(f"{self.command} {self.path.split('?', 1)[0]} -> {args[1] if len(args) > 1 else ''}\n")

    def _send(self, status: int, body: bytes = b"", ctype: str = "text/plain; charset=utf-8", extra: Mapping[str, str] | None = None) -> None:
        self.send_response(status)
        for key, value in {**SECURITY_HEADERS, **(extra or {})}.items():
            self.send_header(key, value)
        self.send_header("Content-Type", ctype)
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        if self.command != "HEAD":
            self.wfile.write(body)

    def _route(self) -> None:
        path = self.path.split("?", 1)[0]
        if path == "/healthz":
            return self._send(HTTPStatus.OK, b"ok")
        ok, _reason = authenticate(self.headers, self.config, self.verify)
        if not ok:
            return self._send(HTTPStatus.UNAUTHORIZED, b"Sign in required.")
        if self.config.demo and path == "/demo":
            mode = (self.path.partition("mode=")[2].split("&")[0]) or "off"
            if mode not in DEMO_MODES:
                return self._send(HTTPStatus.BAD_REQUEST, b"Unknown mode.")
            self.demo_state["mode"] = mode
            return self._send(HTTPStatus.OK, f"Demo mode: {mode}".encode())
        if path == "/data.json":
            mode = self.demo_state.get("mode", "off") if self.config.demo else "off"
            if mode == "expired":
                return self._send(HTTPStatus.FOUND, b"", extra={"Location": "/cdn-cgi/access/login"})
            if mode == "offline":
                return self._send(HTTPStatus.SERVICE_UNAVAILABLE, b"Unavailable.")
            build = "demo-new-version" if mode == "update" else self.build
            body = json.dumps(load_snapshot(self.config.snapshot), separators=(",", ":")).encode("utf-8")
            etag = '"' + hashlib.sha256(body).hexdigest()[:16] + '"'
            if self.headers.get("If-None-Match") == etag:
                return self._send(HTTPStatus.NOT_MODIFIED, b"", extra={"ETag": etag, BUILD_HEADER: build})
            return self._send(HTTPStatus.OK, body, "application/json; charset=utf-8", {"ETag": etag, BUILD_HEADER: build})
        entry = FILES.get(path)
        if not entry:
            return self._send(HTTPStatus.NOT_FOUND, b"Not found.")
        name, ctype = entry
        return self._send(HTTPStatus.OK, (STATIC / name).read_bytes(), ctype)

    def do_GET(self) -> None:
        self._route()

    do_HEAD = do_GET

    def _refuse(self) -> None:
        self._send(HTTPStatus.METHOD_NOT_ALLOWED, b"Not allowed.", extra={"Allow": "GET, HEAD"})

    def do_POST(self) -> None:
        if self.path != "/report" or not self.config.reports:
            return self._refuse()
        ok, _reason = authenticate(self.headers, self.config, self.verify)
        if not ok:
            return self._send(HTTPStatus.UNAUTHORIZED, b"Sign in required.")
        length_text = self.headers.get("Content-Length", "")
        if self.headers.get("Content-Type", "").split(";", 1)[0].strip().lower() != "application/json" or not (length_text.isascii() and length_text.isdigit()):
            return self._send(HTTPStatus.BAD_REQUEST, b"Not accepted.")
        if int(length_text) > REPORT_BODY_MAX:
            return self._send(HTTPStatus.REQUEST_ENTITY_TOO_LARGE, b"Too big.")
        if not REPORT_SLOTS.acquire(timeout=15):
            return self._send(HTTPStatus.SERVICE_UNAVAILABLE, b"Busy.")
        try:
            body = self.rfile.read(int(length_text))
            kept = len(body) == int(length_text) and keep_report(Path(self.config.reports), signed_in_address(self.headers, self.config, self.verify), body)
        except Exception:
            kept = False
        finally:
            REPORT_SLOTS.release()
        return self._send(HTTPStatus.OK, b"ok") if kept else self._send(HTTPStatus.SERVICE_UNAVAILABLE, b"Not kept.")

    do_PUT = do_PATCH = do_DELETE = do_OPTIONS = _refuse


def serve(config: Config, verify: Callable[[str], dict[str, Any]] | None) -> ThreadingHTTPServer:
    handler = type("BoundHandler", (Handler,), {"config": config, "verify": staticmethod(verify) if verify else None, "build": build_id(), "demo_state": {}})
    return ThreadingHTTPServer((config.host, config.port), handler)


def main() -> int:
    config = Config(os.environ)
    config.check()
    verify = None if config.insecure else make_verifier(config)
    httpd = serve(config, verify)
    print(f"export board listening on {config.host}:{config.port} ({'PREVIEW, no sign-in check' if config.insecure else 'Cloudflare Access required'})", file=sys.stderr)
    try:
        httpd.serve_forever()
    except KeyboardInterrupt:
        pass
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
