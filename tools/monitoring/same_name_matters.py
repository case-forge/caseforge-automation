from __future__ import annotations

import datetime as dt
from typing import Any


def _day(value: Any) -> dt.date | None:
    try:
        return dt.date.fromisoformat(str(value or "")[:10])
    except ValueError:
        return None


def _name_key(value: Any) -> str:
    return " ".join(str(value or "").lower().split())


def referral_day(*candidates: Any) -> str:
    for value in candidates:
        if _day(value):
            return str(value)[:10]
    return ""


def close_pairs(rows: list[dict[str, Any]], *, days: int | None = None, hidden: set[str] | None = None) -> list[tuple[str, str]]:
    if days is None:
        from onboarding.pipeline.board_sink import REPEAT_REFERRAL_DAYS as days
    hidden = hidden or set()
    by_name: dict[str, list[tuple[dt.date, int, str]]] = {}
    for row in rows:
        mid = str(row.get("matter_id") or "").strip()
        when, name = _day(row.get("referred")), _name_key(row.get("client_name"))
        if not mid or mid in hidden or not when or not name:
            continue
        by_name.setdefault(name, []).append((when, int(mid) if mid.isdigit() else 0, mid))
    pairs: list[tuple[str, str]] = []
    for group in by_name.values():
        group.sort()
        for i, (when, _n, mid) in enumerate(group):
            for later_when, _ln, later_mid in group[i + 1 :]:
                if (later_when - when).days < days:
                    pairs.append((mid, later_mid))
    return sorted(pairs, key=lambda p: (int(p[0]) if p[0].isdigit() else 0, int(p[1]) if p[1].isdigit() else 0))


def scan() -> dict[str, Any]:
    try:
        import clientdb_sql
        from onboarding import client_removal

        with clientdb_sql.get_connection() as conn:
            cursor = conn.cursor()
            cursor.execute(
                "SELECT matter_id, canonical_name, referral_sent_at, source_email_sent_at, created_utc FROM matters"
            )
            rows = [{"matter_id": r[0], "client_name": r[1], "referred": referral_day(r[2], r[3], r[4])} for r in cursor.fetchall()]
        pairs = close_pairs(rows, hidden=client_removal.hidden_ids())
    except Exception as exc:
        return {"available": False, "error": f"{type(exc).__name__}: {exc}"}
    return {"available": True, "pairs": [list(p) for p in pairs]}


def alert_fields(metrics: dict[str, Any]) -> dict[str, Any] | None:
    if not metrics.get("available"):
        return None
    pairs = [list(p) for p in metrics.get("pairs") or []]
    if not pairs:
        return None
    shape = ",".join("+".join(p) for p in pairs)
    return {
        "key": f"clientdb:same-name-matters:{shape}",
        "severity": "amber",
        "title": "Two matters for one client name were referred under 14 days apart",
        "summary": f"{len(pairs)} pair(s): " + "; ".join("matters " + " and ".join(p) for p in pairs[:20]) + ".",
        "next_action": (
            "Open both. A phantom (a status chase made into a matter) is removed through the client removal tool; a case split "
            "into two matters is deliberate and is left. issue."
        ),
        "metrics": {"pairs": len(pairs), "matter_pairs": pairs[:50]},
    }
