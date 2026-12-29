#!/usr/bin/env python3
from __future__ import annotations

import datetime as dt
import json
import math
import re
import sqlite3
from pathlib import Path
from typing import Any, Callable, Iterable

WINDOW_HOURS = 24
HOUR = 1
REFUSAL_PER_HOUR = 5
QUEUE_START_P95_SECONDS = 60.0
QUEUE_MIN_JOBS = 10

AUTH_ERROR_RE = re.compile(r"not logged in|/login|\b401\b|authentication|key was refused", re.IGNORECASE)
REFUSAL_RE = re.compile(r"\bHTTP (402|403)\b")
CLAUDE_TOKEN_ENV = "CLAUDE_CODE_OAUTH_TOKEN"


def _iso(moment: dt.datetime) -> str:
    return moment.astimezone(dt.timezone.utc).isoformat().replace("+00:00", "Z")


def _since(hours: int, now: dt.datetime | None) -> str:
    current = now or dt.datetime.now(dt.timezone.utc)
    if current.tzinfo is None:
        current = current.replace(tzinfo=dt.timezone.utc)
    return _iso(current - dt.timedelta(hours=hours))


def _role_of(route_label: Any) -> str:
    parts = str(route_label or "").split(":")
    return parts[2] if len(parts) >= 3 and parts[2] else "(no role)"


def _attempts(payload_json: Any) -> list[dict[str, Any]]:
    try:
        attempts = json.loads(payload_json or "{}").get("attempts")
    except (TypeError, ValueError, AttributeError):
        return []
    return [a for a in attempts if isinstance(a, dict)] if isinstance(attempts, list) else []


def _bump(table: dict[str, int], key: str, by: int = 1) -> None:
    table[key] = table.get(key, 0) + by


def model_attempt_metrics(conn: sqlite3.Connection, *, now: dt.datetime | None = None) -> dict[str, Any]:
    empty: dict[str, Any] = {
        "available": False,
        "window_hours": WINDOW_HOURS,
        "claude_attempts": {"count": 0, "by_role": {}},
        "auth_errors": {"count": 0, "by_role": {}, "by_backend": {}},
        "openrouter_refusals": {"last_hour": 0, "by_code": {}},
        "anthropic_direct": {"count": 0, "by_role": {}},
    }
    try:
        rows = conn.execute(
            "SELECT recorded_at, route_label, payload_json FROM model_context_events WHERE recorded_at >= ?",
            (_since(WINDOW_HOURS, now),),
        ).fetchall()
    except sqlite3.Error:
        return empty
    hour_start = _since(HOUR, now)
    out = {**empty, "available": True}
    claude, auth, refusals, via = out["claude_attempts"], out["auth_errors"], out["openrouter_refusals"], out["anthropic_direct"]
    for recorded_at, route_label, payload_json in rows:
        role = _role_of(route_label)
        for attempt in _attempts(payload_json):
            backend = str(attempt.get("backend") or "")
            error = str(attempt.get("error") or "")
            model = str(attempt.get("model") or "")
            if backend == "claude":
                claude["count"] += 1
                _bump(claude["by_role"], role)
            if error and AUTH_ERROR_RE.search(error):
                auth["count"] += 1
                _bump(auth["by_role"], role)
                _bump(auth["by_backend"], backend or "(none)")
            if backend == "openrouter" and str(recorded_at or "") >= hour_start:
                match = REFUSAL_RE.search(error)
                if match:
                    refusals["last_hour"] += 1
                    _bump(refusals["by_code"], match.group(1))
            if backend == "anthropic":
                via["count"] += 1
                _bump(via["by_role"], role)
    return out


def _percentile(values: list[float], fraction: float) -> float:
    ordered = sorted(values)
    return ordered[min(len(ordered) - 1, max(0, math.ceil(fraction * len(ordered)) - 1))]


def _parse(moment: Any) -> dt.datetime | None:
    try:
        return dt.datetime.fromisoformat(str(moment).replace("Z", "+00:00"))
    except ValueError:
        return None


def queue_start_metrics(conn: sqlite3.Connection, *, now: dt.datetime | None = None) -> dict[str, Any]:
    try:
        rows = conn.execute(
            "SELECT created_utc, started_utc FROM agent_jobs WHERE job_type = 'mail-intake' AND created_utc >= ? "
            "AND started_utc IS NOT NULL AND started_utc <> ''",
            (_since(HOUR, now),),
        ).fetchall()
    except sqlite3.Error:
        return {"available": False, "jobs": 0, "p95_seconds": 0.0}
    waits = []
    for created, started in rows:
        a, b = _parse(created), _parse(started)
        if a and b:
            waits.append(max(0.0, (b - a).total_seconds()))
    return {
        "available": True,
        "jobs": len(waits),
        "p50_seconds": round(_percentile(waits, 0.5), 1) if waits else 0.0,
        "p95_seconds": round(_percentile(waits, 0.95), 1) if waits else 0.0,
    }




def _cgroup_pids(unit: str, root: Path = Path("/sys/fs/cgroup/system.slice")) -> list[int]:
    try:
        return [int(p) for p in (root / unit / "cgroup.procs").read_text().split() if p.isdigit()]
    except OSError:
        return []


def _environ_names(pid: int, proc: Path = Path("/proc")) -> set[str] | None:
    try:
        raw = (proc / str(pid) / "environ").read_bytes()
    except OSError:
        return None
    return {chunk.split(b"=", 1)[0].decode("utf-8", "replace") for chunk in raw.split(b"\0") if b"=" in chunk}


def claude_token_env_metrics(
    units_dir: Path,
    *,
    pids_for_unit: Callable[[str], Iterable[int]] = _cgroup_pids,
    names_for_pid: Callable[[int], set[str] | None] = _environ_names,
) -> dict[str, Any]:
    holding: list[str] = []
    checked = unreadable = 0
    for service in sorted(Path(units_dir).glob("*.service")):
        pids = list(pids_for_unit(service.name))
        if not pids:
            continue
        names: set[str] = set()
        readable = False
        for pid in pids:
            found = names_for_pid(pid)
            if found is not None:
                readable = True
                names |= found
        if not readable:
            unreadable += 1
            continue
        checked += 1
        if CLAUDE_TOKEN_ENV in names:
            holding.append(service.name)
    return {"checked_units": checked, "unreadable_units": unreadable, "holding": holding}
