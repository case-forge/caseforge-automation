from __future__ import annotations

import datetime as dt
import os
from pathlib import Path
from typing import Any

import firm_profile
import ops_db
from agents import job_queue

FIRM_DOMAINS = firm_profile.load_base_profile().mail_domains
DEFAULT_MAX_AGE_DAYS = 3
_CASEWORK_DDL = """
CREATE TABLE IF NOT EXISTS matter_casework (
    matter_id TEXT PRIMARY KEY,
    enabled INTEGER NOT NULL,
    changed_by TEXT NOT NULL DEFAULT '',
    changed_utc TEXT NOT NULL
);
"""


def _governed(matter_id: str, conn: Any) -> bool:
    return bool(matter_id) and conn.execute("SELECT 1 FROM matter_casework WHERE matter_id = ?", (matter_id,)).fetchone() is not None


def casework_enabled(matter_id: str, *, db_path: str | Path | None = None) -> bool:
    mid = str(matter_id or "").strip()
    if not mid:
        return True
    with job_queue.connect(db_path) as conn:
        conn.executescript(_CASEWORK_DDL)
        row = conn.execute("SELECT enabled FROM matter_casework WHERE matter_id = ?", (mid,)).fetchone()
    return True if row is None else bool(row[0])


def set_matter_casework(
    matter_id: str, enabled: bool | None, by: str, *, db_path: str | Path | None = None
) -> dict[str, Any]:
    mid = str(matter_id or "").strip()
    if not mid.isdigit():
        raise ValueError("matter_id must be a matter number")
    with job_queue.connect(db_path) as conn:
        conn.executescript(_CASEWORK_DDL)
        if enabled is None:
            conn.execute("DELETE FROM matter_casework WHERE matter_id = ?", (mid,))
        else:
            conn.execute(
                "INSERT INTO matter_casework (matter_id, enabled, changed_by, changed_utc) VALUES (?, ?, ?, ?) "
                "ON CONFLICT(matter_id) DO UPDATE SET enabled = excluded.enabled, changed_by = excluded.changed_by, "
                "changed_utc = excluded.changed_utc",
                (mid, 1 if enabled else 0, str(by or "").strip()[:80], ops_db.utc_now_z()),
            )
    return {"matter_id": mid, "casework": enabled}


def filing_hold(
    classification: dict[str, Any],
    message: dict[str, Any],
    *,
    min_confidence: float,
    db_path: str | Path | None = None,
) -> dict[str, str]:
    try:
        matter = classification.get("matter") or {}
        mid = str(matter.get("matter_id") or "").strip()
        if not bool(matter.get("matched")) or not mid.isdigit():
            return {}
        try:
            confidence = float(matter.get("match_confidence") or 0.0)
        except (TypeError, ValueError):
            confidence = 0.0
        if confidence < min_confidence:
            return {}
        if not casework_enabled(mid, db_path=db_path):
            return {"reason": "casework_off"}
        with job_queue.connect(db_path) as conn:
            conn.executescript(_CASEWORK_DDL)
            governed = _governed(mid, conn)
        stale = freshness(message) if governed else ""
        if stale:
            return {"reason": stale}
        return {}
    except Exception as exc:
        record_casework_unreadable(type(exc).__name__)
        return {"reason": "casework_unreadable"}


def _now() -> dt.datetime:
    return dt.datetime.now(dt.timezone.utc)


def max_age_days() -> int:
    try:
        return max(1, int(os.getenv("CASEFORGE_WORKER_MAIL_MAX_AGE_DAYS", "") or DEFAULT_MAX_AGE_DAYS))
    except ValueError:
        return DEFAULT_MAX_AGE_DAYS


def freshness(message: dict[str, Any]) -> str:
    raw = str(message.get("receivedDateTime") or "").strip()
    try:
        received = dt.datetime.fromisoformat(raw.replace("Z", "+00:00"))
    except ValueError:
        return "no_received_time"
    if received.tzinfo is None:
        received = received.replace(tzinfo=dt.timezone.utc)
    return "too_old" if _now() - received > dt.timedelta(days=max_age_days()) else ""


def _record_event(event_name: str, metrics: dict[str, Any]) -> None:
    try:
        from telemetry_sqlite import record_runtime_event

        record_runtime_event(
            {
                "timestamp": dt.datetime.now(dt.timezone.utc).isoformat().replace("+00:00", "Z"),
                "event_name": event_name,
                "runtime_label": os.getenv("CASEFORGE_RUNTIME_LABEL", "worker-mail"),
                "command": "tools/mail_intake/worker_mail.py",
                "files_read": [],
                "files_written": [],
                "metrics": metrics,
            }
        )
    except Exception:
        pass


CASEWORK_UNREADABLE_EVENT = "worker-mail-casework-unreadable"


def record_casework_unreadable(error_type: str) -> None:
    _record_event(
        CASEWORK_UNREADABLE_EVENT,
        {"severity": "amber", "reason": "casework_unreadable", "error": str(error_type or "")[:80]},
    )


def _automatic_reply(state: dict[str, Any]) -> bool:
    route_reasons = set((state.get("deterministic") or {}).get("reasons") or [])
    return bool((state.get("automatic_reply") or {}).get("reasons")) or bool(route_reasons & {"subject_auto_reply", "automatic_reply"})
