from __future__ import annotations

from pathlib import Path
from typing import Any

import ops_db
from onboarding import pipeline as pl
from onboarding.pipeline import wetransfer as wt

LOG_TEMPLATE = "Download permission: {name} gave permission to download the documents."


def granted(matter_id: str, *, db_path: str | Path | None = None) -> bool:
    with ops_db.connect(db_path) as conn:
        return conn.execute("SELECT 1 FROM pipeline_wetransfer_grants WHERE matter_id = ?", (str(matter_id),)).fetchone() is not None


def _stopped_for_wetransfer(summary: str) -> bool:
    return wt.OFF_PHRASE in summary


def pending_matters(matter_ids: list[str], *, db_path: str | Path | None = None) -> set[str]:
    ids = [str(m) for m in matter_ids]
    if not ids:
        return set()
    found: set[str] = set()
    with ops_db.connect(db_path) as conn:
        for start in range(0, len(ids), 500):
            chunk = ids[start : start + 500]
            marks = ", ".join("?" for _ in chunk)
            folder_keys = (pl.FOLDER_STEP, *pl.LEGACY_FOLDER_STEPS)
            keys = ", ".join("?" for _ in folder_keys)
            rows = conn.execute(
                f"SELECT matter_id, step, status, summary, created_utc FROM pipeline_events WHERE matter_id IN ({marks}) "
                f"AND (step IN ({keys}) OR step = 'reset') AND status IN ('ok', 'outside', 'failed', 'info') ORDER BY created_utc DESC, rowid DESC",
                (*chunk, *folder_keys),
            ).fetchall()
            seen: set[str] = set()
            failed_at: dict[str, str] = {}
            for matter, step, status, summary, created in rows:
                if matter in seen:
                    continue
                if step == "reset" or status == "info":
                    if step == "reset":
                        seen.add(matter)
                    continue
                seen.add(matter)
                if status == "failed" and _stopped_for_wetransfer(str(summary)):
                    found.add(matter)
                    failed_at[matter] = str(created)
            for matter, since in failed_at.items():
                moved_on = conn.execute(
                    "SELECT 1 FROM pipeline_events WHERE matter_id = ? AND created_utc > ? AND status IN ('ok', 'outside') "
                    "AND step NOT IN ('record', 'place', 'reset', 'folder', 'fetch') LIMIT 1",
                    (matter, since),
                ).fetchone()
                if moved_on:
                    found.discard(matter)
        granted_rows = conn.execute("SELECT matter_id FROM pipeline_wetransfer_grants").fetchall()
    return found - {str(r[0]) for r in granted_rows}


def pending(matter_id: str, *, db_path: str | Path | None = None) -> bool:
    return str(matter_id) in pending_matters([str(matter_id)], db_path=db_path)


def grant(matter_id: str, by: str, *, note: str = "", db_path: str | Path | None = None) -> dict[str, Any]:
    mid = str(matter_id or "").strip()
    name = " ".join(str(by or "").split())
    if not mid.isdigit():
        raise pl.PipelineError("matter_id must be a matter number")
    if not name:
        raise pl.PipelineError("type your name first")
    if not pending(mid, db_path=db_path):
        raise pl.PipelineError("nothing is waiting for a download permission on this matter")
    when = ops_db.utc_now_z()
    with ops_db.connect(db_path) as conn:
        conn.execute(
            "INSERT OR REPLACE INTO pipeline_wetransfer_grants (matter_id, granted_by, granted_utc, note) VALUES (?, ?, ?, ?)",
            (mid, name[:80], when, str(note)[:300]),
        )
    pl.log_event(mid, pl.FOLDER_STEP, "ok", LOG_TEMPLATE.format(name=name[:80]), name, pl.get_mode(db_path=db_path), db_path=db_path)
    pl.forget_cached(mid)
    return {"ok": True, "matter_id": mid, "granted_by": name[:80], "granted_utc": when}
