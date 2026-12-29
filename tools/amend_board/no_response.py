from __future__ import annotations

import json
import sys
from pathlib import Path
from typing import Any

TOOLS_DIR = Path(__file__).resolve().parents[1]
if str(TOOLS_DIR) not in sys.path:
    sys.path.insert(0, str(TOOLS_DIR))

from amend_board import links, site_module

store = site_module("amend_store")

FLAG = "no_response"
WAITING_FLAG = "waiting_client"
SET_BY = "amendment board"
REASON = "Did not answer the nudges and their amendment link ran out"


def _flags_set(ops, matter_ids: list[str]) -> dict[str, set[str]]:
    out: dict[str, set[str]] = {m: set() for m in matter_ids}
    if not matter_ids:
        return out
    marks = ",".join("?" for _ in matter_ids)
    rows = ops.execute(
        f"SELECT matter_id, flag_name, reason FROM matter_flags WHERE is_set = 1 AND flag_name IN (?, ?) AND matter_id IN ({marks})",
        (FLAG, WAITING_FLAG, *matter_ids),
    ).fetchall()
    for matter, name, reason in rows:
        out.setdefault(str(matter), set()).add(name if name != FLAG or (reason or "") == REASON else "no-response-by-hand")
    return out


def apply(*, db_path: str | Path | None = None, ops_path: str | Path | None = None, now: Any = None) -> dict[str, list[str]]:
    import ops_db
    from vergil import client_edits

    stamp = store.utc_z(now)
    conn = links.open_store(db_path)
    try:
        matters: dict[str, dict[str, Any]] = {}
        for matter_id, state, expires, created, token_hash in conn.execute("SELECT matter_id, state, expires_at, created_at, token_hash FROM links ORDER BY created_at").fetchall():
            row = matters.setdefault(str(matter_id), {"answered": False})
            row["newest"] = {"state": state, "expires": expires, "hash": token_hash}
            if state in (store.SUBMITTED, store.SIGNED):
                row["answered"] = True
        for (matter_id,) in conn.execute("SELECT matter_id FROM signings").fetchall():
            matters.setdefault(str(matter_id), {"answered": False})["answered"] = True
        for (matter_id,) in conn.execute("SELECT l.matter_id FROM submissions s JOIN links l USING (token_hash)").fetchall():
            matters.setdefault(str(matter_id), {"answered": False})["answered"] = True
    finally:
        conn.close()

    out: dict[str, list[str]] = {"set": [], "cleared": []}
    with ops_db.connect(ops_path) as ops:
        flags = _flags_set(ops, list(matters))
        cleared = {str(m): str(at or "") for m, at in ops.execute("SELECT matter_id, set_at FROM matter_flags WHERE flag_name = ? AND is_set = 0", (FLAG,)).fetchall()}
    from onboarding.pipeline import board_sink

    finished = board_sink.finished_ids(list(matters), db_path=ops_path)
    for matter_id, row in sorted(matters.items()):
        newest = row.get("newest") or {}
        ran_out = newest.get("state") == store.EXPIRED or (newest.get("state") == store.LIVE and str(newest.get("expires") or "") <= stamp)
        waiting = WAITING_FLAG in flags.get(matter_id, set())
        have = FLAG in flags.get(matter_id, set())
        if matter_id in finished:
            if have:
                client_edits.set_flag(matter_id=matter_id, flag_name=FLAG, is_set=False, set_by=SET_BY, only_if_reason=REASON, db_path=ops_path)
                out["cleared"].append(matter_id)
        elif ran_out and not row["answered"] and waiting:
            if not have and "no-response-by-hand" not in flags.get(matter_id, set()) and cleared.get(matter_id, "") < str(newest.get("expires") or ""):
                client_edits.set_flag(matter_id=matter_id, flag_name=FLAG, is_set=True, set_by=SET_BY, reason=REASON, db_path=ops_path)
                out["set"].append(matter_id)
        elif have:
            client_edits.set_flag(matter_id=matter_id, flag_name=FLAG, is_set=False, set_by=SET_BY, only_if_reason=REASON, db_path=ops_path)
            out["cleared"].append(matter_id)
    return out


def clear_for(matter_id: str, *, ops_path: str | Path | None = None) -> None:
    from vergil import client_edits

    client_edits.set_flag(matter_id=str(matter_id), flag_name=FLAG, is_set=False, set_by=SET_BY, only_if_reason=REASON, db_path=ops_path)


def main() -> int:
    print(json.dumps(apply()))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
