from __future__ import annotations

import collections
import re
from typing import Any

EVENT_LIMIT = 8
_TABLE_RE = re.compile(r"^[A-Za-z_][A-Za-z0-9_]*$")


def stuck(matter_id: str = "") -> dict[str, Any]:
    from documents import attendance_note_drafts

    notes = attendance_note_drafts.stuck_notes(matter_id or None)
    return {
        "count": len(notes),
        "by_reason": dict(collections.Counter(n["why"] for n in notes)),
        "by_matter": dict(collections.Counter(n["matter_id"] for n in notes)),
        "notes": notes,
    }


def recent_events(matter_id: str, limit: int = EVENT_LIMIT) -> list[dict[str, str]]:
    import ops_db

    with ops_db.connect() as conn:
        rows = conn.execute(
            "SELECT created_utc, step, status, summary, by_name FROM pipeline_events WHERE matter_id = ? "
            "ORDER BY created_utc DESC LIMIT ?",
            (str(matter_id), int(limit)),
        ).fetchall()
    return [
        {"when": str(r[0])[:16], "step": r[1], "status": r[2], "summary": str(r[3])[:160], "by": r[4]} for r in rows
    ]


def state(query: str = "", matter_id: str = "") -> dict[str, Any]:
    from agwu import matter_snapshot as snap_mod

    if matter_id:
        import clientdb_sql

        row = clientdb_sql.get_client_by_matter_id(str(matter_id))
        if not row:
            return {"status": "not_found", "matter_id": str(matter_id)}
        query = str(row.get("client_name") or "")
        mid = str(matter_id)
    else:
        mid = ""
    snap = snap_mod.matter_snapshot(query, caller="agwu.state").as_dict()
    mid = mid or snap.get("matter_id") or ""
    out: dict[str, Any] = {"snapshot": snap}
    if mid:
        out["stuck_notes"] = stuck(mid)
        out["recent_events"] = recent_events(mid)
        out["next"] = f"python3 -m onboarding.pipeline status --matter-id {mid}"
    return out


def schema(table: str = "") -> dict[str, Any]:
    import ops_db

    with ops_db.connect() as conn:
        if not table:
            names = [r[0] for r in conn.execute("SELECT name FROM sqlite_master WHERE type = 'table' ORDER BY name")]
            return {"tables": names}
        if not _TABLE_RE.match(table):
            raise ValueError("a table name is letters, digits and underscores")
        cols = conn.execute(f"PRAGMA table_info({table})").fetchall()
        if not cols:
            raise ValueError(f"no table called {table}")
        return {"table": table, "columns": [{"name": c[1], "type": c[2], "not_null": bool(c[3])} for c in cols]}
