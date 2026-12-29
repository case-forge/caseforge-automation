from __future__ import annotations

import datetime as dt
import json
import logging
import re
from pathlib import Path
from typing import Any
from london_time import parse_utc as _parse_utc

log = logging.getLogger(__name__)

STALE_AFTER_MINUTES = 45

SEVERITIES = ("red", "amber", "info", "green")
CATEGORIES = ("health", "housekeeping")

_PATH_RE = re.compile(r"(?:(?<![\w.])~?/(?:[\w.@+-]+/)+[\w.@+-]*|\b[A-Za-z]:\\[^\s`'\"]+)")


def snapshot_path() -> Path:
    import monitoring.ops_supervisor as ops_supervisor_lib

    return Path(ops_supervisor_lib.DEFAULT_OUT)


def scrub_paths(text: str) -> str:
    return _PATH_RE.sub("[path]", str(text or ""))


def _age_minutes(metrics: Any) -> int | None:
    if not isinstance(metrics, dict):
        return None
    minutes = metrics.get("age_minutes")
    if isinstance(minutes, (int, float)) and not isinstance(minutes, bool) and minutes >= 0:
        return int(minutes)
    hours = metrics.get("age_hours")
    if isinstance(hours, (int, float)) and not isinstance(hours, bool) and hours >= 0:
        return int(hours * 60)
    return None


def _dealt_with_id(raw: dict) -> str:
    from monitoring import court_ws_dealt_with

    return court_ws_dealt_with.finding_id(str(raw.get("key") or ""))


def _without_dealt(payload: dict) -> dict:
    from monitoring import court_ws_dealt_with, ops_supervisor

    alerts = [a for a in list(payload.get("alerts") or []) if isinstance(a, dict)]
    if not any(_dealt_with_id(a) for a in alerts):
        return payload
    try:
        dealt = court_ws_dealt_with.dealt_ids()
    except Exception as exc:
        log.warning("dealt-with list unreadable: %s", type(exc).__name__)
        return payload
    left = [a for a in alerts if _dealt_with_id(a) not in dealt]
    if len(left) == len(alerts):
        return payload
    return {**payload, "alerts": left, "overall_severity": ops_supervisor._overall_severity(left)}


def open_finding(finding: str, path: Path | None = None) -> bool:
    try:
        payload = json.loads((path or snapshot_path()).read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return False
    alerts = payload.get("alerts") if isinstance(payload, dict) else None
    return bool(finding) and any(_dealt_with_id(a) == finding for a in alerts or [] if isinstance(a, dict))


def _alert(raw: dict) -> dict:
    severity = str(raw.get("severity") or "info").lower()
    category = str(raw.get("category") or "health").lower()
    return {
        "severity": severity if severity in SEVERITIES else "info",
        "category": category if category in CATEGORIES else "health",
        "title": scrub_paths(str(raw.get("title") or "").strip()) or "Untitled alert",
        "next_action": scrub_paths(str(raw.get("next_action") or "").strip()),
        "kind": str(raw.get("kind") or "state"),
        "age_minutes": _age_minutes(raw.get("metrics")),
        "dealt_with_id": _dealt_with_id(raw),
    }


def reduce_snapshot(payload: dict | None, *, now: dt.datetime) -> dict:
    if not isinstance(payload, dict):
        return {
            "available": False,
            "generated_at": "",
            "snapshot_age_minutes": None,
            "stale": True,
            "overall_severity": "unknown",
            "housekeeping_severity": "unknown",
            "alerts": [],
        }
    generated = str(payload.get("generated_at") or "")
    when = _parse_utc(generated)
    age = max(0, int((now - when).total_seconds() // 60)) if when else None
    overall = str(payload.get("overall_severity") or "unknown").lower()
    housekeeping = str(payload.get("housekeeping_severity") or "green").lower()
    order = {s: i for i, s in enumerate(SEVERITIES)}
    alerts = [_alert(a) for a in list(payload.get("alerts") or []) if isinstance(a, dict)]
    alerts.sort(key=lambda a: (order[a["severity"]], a["title"]))
    return {
        "available": True,
        "generated_at": generated,
        "snapshot_age_minutes": age,
        "stale": age is None or age > STALE_AFTER_MINUTES,
        "overall_severity": overall if overall in SEVERITIES else "unknown",
        "housekeeping_severity": housekeeping if housekeeping in SEVERITIES else "unknown",
        "alerts": alerts,
    }


def load(path: Path | None = None, *, now: dt.datetime | None = None) -> dict:
    target = path or snapshot_path()
    try:
        payload = json.loads(target.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        payload = None
    if isinstance(payload, dict):
        payload = _without_dealt(payload)
    return reduce_snapshot(payload, now=now or dt.datetime.now(dt.timezone.utc))
