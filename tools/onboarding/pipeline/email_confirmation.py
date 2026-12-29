from __future__ import annotations

from pathlib import Path

import ops_db


def confirmed_addresses(matter_id: object, *, db_path: str | Path | None = None) -> list[str]:
    mid = str(matter_id or "").strip()
    if not mid:
        return []
    try:
        with ops_db.connect(db_path) as conn:
            rows = conn.execute("SELECT address FROM client_email_confirmations WHERE matter_id = ?", (mid,)).fetchall()
    except Exception:
        return []
    return [str(r[0]) for r in rows]
