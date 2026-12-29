from __future__ import annotations

import datetime as dt
import json
import os
import re
import socket
import sys
from pathlib import Path
from typing import Any

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

import malware_scan

WINDOW_DAYS = 7
UNSCANNED_WINDOW_HOURS = 24
_VERSION = re.compile(r"^ClamAV\s+(?P<version>\S+?)/(?P<db>\d+)/(?P<date>.+)$")


def _parse_time(value: str) -> dt.datetime | None:
    try:
        return dt.datetime.strptime(value, "%Y-%m-%dT%H:%M:%SZ").replace(tzinfo=dt.timezone.utc)
    except (TypeError, ValueError):
        return None


def daemon_version(path: str | None = None, timeout: float = 5.0) -> dict[str, Any]:
    out: dict[str, Any] = {"answering": False, "version": "", "db": 0, "signature_date": ""}
    try:
        with socket.socket(socket.AF_UNIX, socket.SOCK_STREAM) as sock:
            sock.settimeout(timeout)
            sock.connect(path or malware_scan.socket_path())
            sock.sendall(b"zVERSION\0")
            reply = b""
            while not reply.endswith(b"\0"):
                part = sock.recv(512)
                if not part:
                    break
                reply += part
    except Exception:
        return out
    text = reply.rstrip(b"\0").decode("utf-8", "replace").strip()
    found = _VERSION.match(text)
    if not found:
        return out
    out.update(answering=True, version=found.group("version"), db=int(found.group("db")))
    try:
        out["signature_date"] = dt.datetime.strptime(found.group("date").strip(), "%a %b %d %H:%M:%S %Y").replace(tzinfo=dt.timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")
    except ValueError:
        pass
    return out


def _rows(path: Path) -> list[dict[str, Any]]:
    rows: list[dict[str, Any]] = []
    try:
        for line in path.read_text(encoding="utf-8").splitlines():
            try:
                row = json.loads(line)
            except ValueError:
                continue
            if isinstance(row, dict):
                rows.append(row)
    except OSError:
        pass
    return rows


def status(*, now: dt.datetime | None = None, version: dict[str, Any] | None = None, log_path: Path | None = None) -> dict[str, Any]:
    now = now or dt.datetime.now(dt.timezone.utc)
    if not os.path.exists(malware_scan.socket_path()):
        return {"skipped": True}
    ver = version if version is not None else daemon_version()
    signature_age_days: int | None = None
    sig = _parse_time(str(ver.get("signature_date") or ""))
    if sig is not None:
        signature_age_days = max(0, (now - sig).days)
    week = now - dt.timedelta(days=WINDOW_DAYS)
    day = now - dt.timedelta(hours=UNSCANNED_WINDOW_HOURS)
    hits: list[dict[str, str]] = []
    oversize_archives = 0
    unscanned = 0
    for row in _rows(log_path or malware_scan.log_path()):
        at = _parse_time(str(row.get("at") or ""))
        if at is None or at < week:
            continue
        if row.get("status") == "infected":
            hits.append({"at": str(row.get("at")), "signature": str(row.get("signature") or "unknown")})
        elif row.get("status") == "unscanned" and row.get("detail") == malware_scan.OVERSIZE:
            if row.get("archive"):
                oversize_archives += 1
        elif row.get("status") == "unscanned" and at >= day:
            unscanned += 1
    breaker = malware_scan.read_breaker()
    return {
        "skipped": False,
        "answering": bool(ver.get("answering")),
        "version": str(ver.get("version") or ""),
        "signature_age_days": signature_age_days,
        "hits": hits,
        "oversize_archives": oversize_archives,
        "unscanned": unscanned,
        "breaker_open": float(breaker.get("until") or 0) > now.timestamp(),
    }


if __name__ == "__main__":
    print(json.dumps(status(), indent=2, sort_keys=True))
