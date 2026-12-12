from __future__ import annotations

from typing import Any

_SKIP_SUFFIXES = ("_id", "_key", "_utc", "_at", "_by")
_SKIP_NAMES = {"id", "created", "updated", "closed"}


def _blank(value: Any) -> bool:
    return value is None or (isinstance(value, str) and not value.strip())


def _empty_columns(row: dict[str, Any]) -> list[str]:
    return sorted(
        col for col, value in row.items()
        if _blank(value) and col not in _SKIP_NAMES and not col.endswith(_SKIP_SUFFIXES)
    )


def empty_for_matter(matter_id: str) -> dict[str, Any]:
    import clientdb_sql
    from vergil import missing_info

    client = clientdb_sql.get_client_by_matter_id(str(matter_id))
    if not client:
        return {"matter_id": str(matter_id), "found": False}
    return {
        "matter_id": str(matter_id),
        "found": True,
        "gaps": missing_info.missing_fields(client),
        "client_empty": _empty_columns(client),
        "parties": [
            {"party_id": str(p.get("party_id")), "role": p.get("role"), "empty": _empty_columns(p)}
            for p in clientdb_sql.list_parties(str(matter_id))
        ],
        "children": [
            {"child_id": str(c.get("child_id") or c.get("id") or ""), "empty": _empty_columns(c)}
            for c in clientdb_sql.list_children(str(matter_id))
        ],
    }


def matters_with_open_flag(field_name: str, db_path: Any = None) -> list[str]:
    import ops_db

    with ops_db.connect(db_path) as conn:
        rows = conn.execute(
            "SELECT DISTINCT matter_id FROM field_review_flags WHERE field_name = ? AND status = 'open'", (field_name,)
        ).fetchall()
    return sorted((str(r[0]) for r in rows), key=lambda m: (len(m), m))


def report(matter_ids: list[str], open_flag: str = "") -> list[dict[str, Any]]:
    ids = [str(m) for m in matter_ids]
    if open_flag:
        ids += [m for m in matters_with_open_flag(open_flag) if m not in ids]
    return [empty_for_matter(m) for m in ids]
