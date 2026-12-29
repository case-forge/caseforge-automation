from __future__ import annotations

import sys
from pathlib import Path
from typing import Any

TOOLS_DIR = Path(__file__).resolve().parents[1]
if str(TOOLS_DIR) not in sys.path:
    sys.path.insert(0, str(TOOLS_DIR))

FLAG_WS = "unsigned_ws"
FLAG_LOA = "unsigned_loa"
FLAGS = (FLAG_WS, FLAG_LOA)
LEGACY_FLAG = "unsigned"
SET_BY = "Case flow nudge"
REASON = "A nudge was sent because signing was not finished"


def _write(matter_id: str, flag: str, is_set: bool, ops_path: Any) -> None:
    from vergil import client_edits

    if is_set:
        client_edits.set_flag(matter_id=str(matter_id), flag_name=flag, is_set=True, set_by=SET_BY, reason=REASON, db_path=ops_path)
    else:
        client_edits.set_flag(matter_id=str(matter_id), flag_name=flag, is_set=False, set_by=SET_BY, only_if_reason=REASON, db_path=ops_path)


def mark(matter_id: str, *, ops_path: Any = None, signing: Any = None) -> bool:
    try:
        from onboarding.pipeline import board_sink

        if board_sink.finished_ids([str(matter_id)], db_path=ops_path):
            return False
        if signing is None:
            try:
                from onboarding.pipeline import pipeline, signing_state

                signing = signing_state.read(pipeline.load_context(str(matter_id)))
            except Exception:
                signing = None
        ws, loa = (True, True) if signing is None else (signing.ws.state != "signed", signing.loa.state != "signed")
        for flag, on in ((FLAG_WS, ws), (FLAG_LOA, loa)):
            if on:
                _write(matter_id, flag, True, ops_path)
        return True
    except Exception:
        return False


def sync(matter_id: str, signing: Any, *, ops_path: Any = None) -> bool:
    try:
        for flag, doc in ((FLAG_WS, signing.ws), (FLAG_LOA, signing.loa)):
            if doc.state == "signed":
                _write(matter_id, flag, False, ops_path)
        _write(matter_id, LEGACY_FLAG, False, ops_path)
        return True
    except Exception:
        return False


def clear(matter_id: str, *, ops_path: Any = None) -> bool:
    try:
        for flag in (*FLAGS, LEGACY_FLAG):
            _write(matter_id, flag, False, ops_path)
        return True
    except Exception:
        return False


def flagged(ops: Any) -> list[str]:
    marks = ",".join("?" for _ in (*FLAGS, LEGACY_FLAG))
    rows = ops.execute(f"SELECT matter_id FROM matter_flags WHERE flag_name IN ({marks}) AND is_set = 1 AND reason = ?", (*FLAGS, LEGACY_FLAG, REASON)).fetchall()
    return sorted({str(r[0]) for r in rows})
