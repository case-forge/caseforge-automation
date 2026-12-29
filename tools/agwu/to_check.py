from __future__ import annotations

from collections import Counter
from pathlib import Path
from typing import Any


def _rule_result(rules: dict, field: str, matter: str) -> str:
    rule = rules.get(field)
    if rule is None:
        return "no rule"
    try:
        return rule(matter)
    except Exception as exc:
        return f"could not be re-checked ({type(exc).__name__})"


def flag_rows(*, status: str = "open", field: str = "", values: bool = False, db_path: str | Path | None = None) -> list[dict[str, Any]]:
    import ops_db

    if status not in ("open", "cleared", "all"):
        raise ValueError("status is open, cleared or all")
    where, params = [], []
    if status != "all":
        where.append("status = ?")
        params.append(status)
    if field:
        where.append("field_name = ?")
        params.append(field)
    cols = "review_id, matter_id, field_name, status, flagged_by, flagged_at, resolved_by, resolved_at" + (", value_snapshot" if values else "")
    with ops_db.connect(db_path) as conn:
        conn.row_factory = None
        rows = conn.execute(
            f"SELECT {cols} FROM field_review_flags" + (" WHERE " + " AND ".join(where) if where else ""), params
        ).fetchall()
    names = [c.strip() for c in cols.split(",")]
    out = [dict(zip(names, r)) for r in rows]
    return sorted(out, key=lambda d: (d["field_name"], len(str(d["matter_id"])), str(d["matter_id"])))


def report(*, verify: bool = False, ids: bool = False, db_path: str | Path | None = None) -> dict[str, Any]:
    import ops_db

    with ops_db.connect(db_path) as conn:
        conn.row_factory = None
        rows = conn.execute(
            "SELECT review_id, matter_id, field_name, resolved_by, resolved_at FROM field_review_flags"
        ).fetchall()
        last_day = conn.execute(
            "SELECT COUNT(*) FROM field_review_flags WHERE resolved_at >= datetime('now', '-1 day')"
        ).fetchone()[0]
    open_rows = [r for r in rows if not r[4]]
    done_rows = [r for r in rows if r[4]]
    out: dict[str, Any] = {
        "open": {
            "flags": len(open_rows),
            "matters": len({r[1] for r in open_rows}),
            "by_type": dict(Counter(r[2] for r in open_rows).most_common()),
        },
        "cleared": {
            "flags": len(done_rows),
            "matters": len({r[1] for r in done_rows}),
            "last_24h": last_day,
            "by": dict(Counter(r[3] or "unknown" for r in done_rows).most_common()),
        },
    }
    if not verify and not ids:
        return out

    from vergil import client_edits

    rules = client_edits._FLAG_RECHECKS
    if verify:
        open_now = Counter()
        wrong_by: Counter = Counter()
        for _rid, matter, field, by, _at in done_rows:
            if _rule_result(rules, field, matter) not in ("", "no rule"):
                wrong_by[(field, by or "unknown")] += 1
        for _rid, matter, field, _by, _at in open_rows:
            result = _rule_result(rules, field, matter)
            open_now["no_rule" if result == "no rule" else "would_clear_now" if not result else "still_wrong"] += 1
        out["verify"] = {
            "open": dict(open_now),
            "resolved_but_wrong": sum(wrong_by.values()),
            "resolved_but_wrong_by": {f"{f} / {b}": n for (f, b), n in wrong_by.most_common()},
        }
    if ids:
        out["needs_a_person"] = sorted(
            {r[1] for r in open_rows if r[2] not in rules}, key=lambda m: (len(m), m)
        )
    return out
