from __future__ import annotations

from pathlib import Path
from typing import Any

import ops_db


def sink(matter_id: str, by: str, reason: str = "", *, db_path: str | Path | None = None) -> None:
    mid = str(matter_id or "").strip()
    who = " ".join(str(by or "").split())[:80]
    if not mid.isdigit():
        raise ValueError("matter_id must be a matter number")
    if not who:
        raise ValueError("say who is doing this")
    why = " ".join(str(reason or "").split())[:300]
    with ops_db.connect(db_path) as conn:
        conn.execute(
            "INSERT INTO pipeline_board_sunk (matter_id, sunk_by, reason, sunk_utc) VALUES (?, ?, ?, ?) "
            "ON CONFLICT(matter_id) DO UPDATE SET sunk_by = excluded.sunk_by, reason = excluded.reason, sunk_utc = excluded.sunk_utc",
            (mid, who, why, ops_db.utc_now_z()),
        )
        ops_db.log_pipeline_event(conn, matter_id=mid, step="board", status="info", summary=f"Moved to the bottom of the status board by {who}" + (f": {why}" if why else "."), by=who, mode="")
        conn.commit()


def clear(matter_id: str, by: str = "", *, db_path: str | Path | None = None) -> bool:
    mid = str(matter_id or "").strip()
    try:
        with ops_db.connect(db_path) as conn:
            cur = conn.execute("DELETE FROM pipeline_board_sunk WHERE matter_id = ?", (mid,))
            if cur.rowcount:
                who = " ".join(str(by or "").split())[:80] or "a person acting for the client"
                ops_db.log_pipeline_event(conn, matter_id=mid, step="board", status="info", summary=f"Back in their normal place on the status board ({who}).", by=who, mode="")
            conn.commit()
            return bool(cur.rowcount)
    except Exception:
        return False


LEFT_FLAGS = ("dropped_out", "transferred", "no_response")


def left_ids_on(conn, matter_ids: list[str] | None = None) -> set[str]:
    try:
        marks = ",".join("?" for _ in LEFT_FLAGS)
        rows = conn.execute(f"SELECT matter_id FROM matter_flags WHERE is_set = 1 AND flag_name IN ({marks})", LEFT_FLAGS).fetchall()
    except Exception:
        return set()
    out = {str(r[0]) for r in rows}
    return out if matter_ids is None else out & {str(m) for m in matter_ids}


def dropped_ids(*, db_path: str | Path | None = None) -> set[str]:
    try:
        with ops_db.connect(db_path) as conn:
            return {str(r[0]) for r in conn.execute("SELECT matter_id FROM matter_flags WHERE is_set = 1 AND flag_name = 'dropped_out'").fetchall()}
    except Exception:
        return set()


REPEAT_REFERRAL_DAYS = 14


def repeat_referrals(rows: list[dict[str, str]]) -> set[str]:
    import datetime as dt

    def day(value: str) -> dt.date | None:
        try:
            return dt.date.fromisoformat(str(value or "")[:10])
        except ValueError:
            return None

    seen: dict[str, list[dt.date]] = {}
    out: set[str] = set()
    for row in sorted(rows, key=lambda r: (day(r.get("date_joined", "")) or dt.date.max, str(r.get("matter_id")))):
        when = day(row.get("date_joined", ""))
        name = " ".join(str(row.get("client_name", "")).lower().split())
        if not when or not name:
            continue
        if any(0 <= (when - earlier).days < REPEAT_REFERRAL_DAYS for earlier in seen.get(name, [])):
            out.add(str(row.get("matter_id")))
        seen.setdefault(name, []).append(when)
    return out


def _who(row: dict[str, Any]) -> str:
    person = str(row.get("person") or "").strip()
    return f"id:{person}" if person else "name:" + " ".join(str(row.get("client_name") or "").lower().split())


def second_rows(rows: list[dict[str, Any]]) -> set[str]:
    kept: dict[str, tuple[Any, ...]] = {}
    for row in rows:
        mid = str(row.get("matter_id"))
        key = (bool(row.get("left")), str(row.get("date_joined") or "9999"), int(mid) if mid.isdigit() else 0, mid)
        who = _who(row)
        if who != "name:" and (who not in kept or key < kept[who]):
            kept[who] = key
    return {str(r.get("matter_id")) for r in rows if _who(r) in kept and kept[_who(r)][3] != str(r.get("matter_id"))}


def ended_beside_open(rows: list[dict[str, Any]]) -> set[str]:
    live = {_who(r) for r in rows if not r.get("left")} - {"name:"}
    return {str(r.get("matter_id")) for r in rows if r.get("left") and _who(r) in live}


FINISHED_FLAGS = ("dropped_out", "transferred", "billed")


def finished_ids(matter_ids: list[str] | None = None, *, db_path: str | Path | None = None) -> set[str]:
    out: set[str] = set()
    try:
        marks = ",".join("?" for _ in FINISHED_FLAGS)
        with ops_db.connect(db_path) as conn:
            out |= {str(r[0]) for r in conn.execute(f"SELECT matter_id FROM matter_flags WHERE is_set = 1 AND flag_name IN ({marks})", FINISHED_FLAGS).fetchall()}
    except Exception:
        pass
    try:
        import clientdb_sql

        with clientdb_sql.get_connection() as conn:
            cur = conn.cursor()
            cur.execute("SELECT matter_id FROM dbo.matters WHERE closed_at IS NOT NULL")
            out |= {str(r[0]) for r in cur.fetchall()}
    except Exception:
        pass
    return out if matter_ids is None else out & {str(m) for m in matter_ids}


def left_ids(matter_ids: list[str] | None = None, *, db_path: str | Path | None = None) -> set[str]:
    try:
        with ops_db.connect(db_path) as conn:
            return left_ids_on(conn, matter_ids)
    except Exception:
        return set()


def sunk_ids(*, db_path: str | Path | None = None) -> set[str]:
    try:
        with ops_db.connect(db_path) as conn:
            return {str(r[0]) for r in conn.execute("SELECT matter_id FROM pipeline_board_sunk")}
    except Exception:
        return set()
