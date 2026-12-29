from __future__ import annotations

import re
from pathlib import Path
from typing import Any

import ops_db

ALERT_KEY_PREFIX = "documents:court-ws-unsigned:"
_ID_RE = re.compile(r"[0-9a-f]{12}(?:-\d{1,3})?")


def finding_id(alert_key: str) -> str:
    key = str(alert_key or "")
    found = key.removeprefix(ALERT_KEY_PREFIX) if key.startswith(ALERT_KEY_PREFIX) else ""
    return found if _ID_RE.fullmatch(found) else ""


def mark(finding: str, by: str, *, db_path: str | Path | None = None) -> dict[str, Any]:
    if not _ID_RE.fullmatch(str(finding or "")):
        raise ValueError("not a court statement alert id")
    name = " ".join(str(by or "").split())[:80]
    if not name:
        raise ValueError("the person pressing must be named")
    with ops_db.connect(db_path) as conn:
        conn.execute(
            "INSERT OR IGNORE INTO court_ws_dealt_with (finding_id, dealt_by, dealt_utc) VALUES (?, ?, ?)",
            (finding, name, ops_db.utc_now_z()),
        )
    return record(finding, db_path=db_path) or {}


def record(finding: str, *, db_path: str | Path | None = None) -> dict[str, Any] | None:
    with ops_db.connect(db_path) as conn:
        row = conn.execute("SELECT dealt_by, dealt_utc FROM court_ws_dealt_with WHERE finding_id = ?", (str(finding),)).fetchone()
    return {"ok": True, "id": str(finding), "dealt_by": row[0], "dealt_utc": row[1]} if row else None


def dealt_ids(*, db_path: str | Path | None = None) -> frozenset[str]:
    with ops_db.connect(db_path) as conn:
        return frozenset(str(r[0]) for r in conn.execute("SELECT finding_id FROM court_ws_dealt_with"))
