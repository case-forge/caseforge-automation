from __future__ import annotations

import datetime as dt
import re
import uuid
from pathlib import Path
from typing import Any

import ops_db

AUTO_FAILED, PERSON_PRESSED = "auto_failed", "person_pressed"
KINDS = (AUTO_FAILED, PERSON_PRESSED)
OPS_CHANGE_LOG_EXCLUDED = {"pipeline_blockers": "the catalogue of Auto's failures: a record the pipeline keeps about itself, not client data a person edits"}

_NUMBER_RE = re.compile(r"\d+")
_TOKEN_RE = re.compile(r"\b[A-Za-z0-9_\-]{20,}\b")


def ensure_table(conn) -> None:
    conn.execute(
        "CREATE TABLE IF NOT EXISTS pipeline_blockers (blocker_id TEXT PRIMARY KEY, matter_id TEXT NOT NULL, step TEXT NOT NULL, "
        "kind TEXT NOT NULL, reason TEXT NOT NULL DEFAULT '', by_name TEXT NOT NULL DEFAULT '', created_utc TEXT NOT NULL)"
    )
    conn.execute("CREATE INDEX IF NOT EXISTS pipeline_blockers_created ON pipeline_blockers (created_utc)")


def fold(reason: str) -> str:
    text = _TOKEN_RE.sub("#", " ".join(str(reason or "").split()))
    return _NUMBER_RE.sub("#", text)[:140].strip().lower()


def record(matter_id: str, step: str, kind: str, reason: str = "", by: str = "", *, db_path: str | Path | None = None) -> None:
    if kind not in KINDS:
        return
    try:
        with ops_db.connect(db_path) as conn:
            ensure_table(conn)
            conn.execute(
                "INSERT INTO pipeline_blockers (blocker_id, matter_id, step, kind, reason, by_name, created_utc) VALUES (?, ?, ?, ?, ?, ?, ?)",
                (uuid.uuid4().hex, str(matter_id), str(step), kind, str(reason or "")[:300], str(by or "")[:80], ops_db.utc_now_z()),
            )
            conn.commit()
    except Exception:
        pass


def report(*, days: int = 30, db_path: str | Path | None = None) -> list[dict[str, Any]]:
    since = (dt.datetime.now(dt.timezone.utc) - dt.timedelta(days=max(1, days))).isoformat().replace("+00:00", "Z")
    with ops_db.connect(db_path) as conn:
        ensure_table(conn)
        rows = conn.execute(
            "SELECT matter_id, step, kind, reason, created_utc FROM pipeline_blockers WHERE created_utc >= ? ORDER BY created_utc", (since,)
        ).fetchall()
    groups: dict[tuple[str, str, str], dict[str, Any]] = {}
    for matter_id, step, kind, reason, created in rows:
        key = (step, kind, fold(reason) if kind == AUTO_FAILED else "")
        group = groups.setdefault(key, {"step": step, "kind": kind, "reason": key[2] or str(reason or ""), "count": 0, "matters": set(), "latest": ""})
        group["count"] += 1
        group["matters"].add(str(matter_id))
        group["latest"] = max(group["latest"], str(created))
    out = [{**g, "matters": len(g["matters"])} for g in groups.values()]
    return sorted(out, key=lambda g: (-g["matters"], -g["count"], g["step"]))
