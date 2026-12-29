from __future__ import annotations

import json
import sys
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Any

TOOLS_DIR = Path(__file__).resolve().parents[1]
if str(TOOLS_DIR) not in sys.path:
    sys.path.insert(0, str(TOOLS_DIR))

FLAG = "round_held"
HOURS = 3
SET_BY = "amendment board"
REASON = "A client's amendment round has waited for a person more than three hours"


def _cutoff(now: Any = None) -> str:
    moment = now if isinstance(now, datetime) else datetime.now(timezone.utc)
    return (moment - timedelta(hours=HOURS)).strftime("%Y-%m-%dT%H:%M:%SZ")


def apply(*, ops_path: str | Path | None = None, now: Any = None) -> dict[str, list[str]]:
    import ops_db
    from onboarding.pipeline import board_sink, step_amend
    from vergil import client_edits

    cutoff = _cutoff(now)
    open_states = tuple(step_amend.OPEN)
    marks = ",".join("?" for _ in open_states)
    with ops_db.connect(ops_path) as ops:
        held = {str(m) for (m,) in ops.execute(
            f"SELECT matter_id FROM pipeline_amend_rounds WHERE status IN ({marks}) AND prepared_utc <= ?",
            (*open_states, cutoff),
        ).fetchall()}
        have = {str(m): str(r or "") for m, r in ops.execute("SELECT matter_id, reason FROM matter_flags WHERE flag_name = ? AND is_set = 1", (FLAG,)).fetchall()}
        cleared_by_hand = {str(m): str(at or "") for m, at in ops.execute("SELECT matter_id, set_at FROM matter_flags WHERE flag_name = ? AND is_set = 0", (FLAG,)).fetchall()}
        opened = {str(m): str(at or "") for m, at in ops.execute(
            f"SELECT matter_id, MAX(prepared_utc) FROM pipeline_amend_rounds WHERE status IN ({marks}) GROUP BY matter_id",
            open_states,
        ).fetchall()}
    with ops_db.connect(ops_path) as ops:
        everyone = sorted(held | set(have))
        held -= board_sink.left_ids_on(ops, everyone) | board_sink.finished_ids(everyone, db_path=ops_path)
    out: dict[str, list[str]] = {"set": [], "cleared": []}
    for matter_id in sorted(held):
        if matter_id not in have and cleared_by_hand.get(matter_id, "") < opened.get(matter_id, ""):
            client_edits.set_flag(matter_id=matter_id, flag_name=FLAG, is_set=True, set_by=SET_BY, reason=REASON, db_path=ops_path)
            out["set"].append(matter_id)
    for matter_id, reason in sorted(have.items()):
        if matter_id not in held and reason == REASON:
            client_edits.set_flag(matter_id=matter_id, flag_name=FLAG, is_set=False, set_by=SET_BY, only_if_reason=REASON, db_path=ops_path)
            out["cleared"].append(matter_id)
    return out


def main() -> int:
    print(json.dumps(apply()))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
