#!/usr/bin/env python3
from __future__ import annotations

import sys
from pathlib import Path
from typing import Any

TOOLS_DIR = Path(__file__).resolve().parents[1]
if str(TOOLS_DIR) not in sys.path:
    sys.path.insert(0, str(TOOLS_DIR))

import graph_files
import ops_db


def _clean(path: str) -> str:
    return "/".join(part for part in str(path or "").replace("\\", "/").split("/") if part)


def matter_root_of(conn, path: str) -> str:
    target = _clean(path).lower()
    best, best_len = "", -1
    for mid, root in conn.execute(
        "SELECT r.matter_id, i.path FROM matter_onedrive_roots r JOIN onedrive_items i "
        "ON i.drive_id = COALESCE(r.drive_id, '') AND i.item_id = r.folder_item_id WHERE i.deleted_at_utc IS NULL"
    ).fetchall():
        base = _clean(root).lower()
        if base and (target == base or target.startswith(base + "/")) and len(base) > best_len:
            best, best_len = str(mid), len(base)
    return best


def where(*, matter_id: str = "", item_id: str = "", path: str = "", db_path: Any = None) -> dict[str, Any]:
    if not (matter_id or item_id or path):
        raise ValueError("give a matter id, an item id or a path")
    with ops_db.connect(db_path) as conn:
        if matter_id:
            row = conn.execute(
                "SELECT i.item_id, i.drive_id, i.path, i.name FROM matter_onedrive_roots r JOIN onedrive_items i "
                "ON i.drive_id = COALESCE(r.drive_id, '') AND i.item_id = r.folder_item_id "
                "WHERE r.matter_id = ? AND i.deleted_at_utc IS NULL LIMIT 1",
                (str(matter_id),),
            ).fetchone()
        elif item_id:
            row = conn.execute("SELECT item_id, drive_id, path, name FROM onedrive_items WHERE item_id = ? AND deleted_at_utc IS NULL LIMIT 1", (item_id,)).fetchone()
        else:
            row = conn.execute("SELECT item_id, drive_id, path, name FROM onedrive_items WHERE path = ? COLLATE NOCASE AND deleted_at_utc IS NULL LIMIT 1", (_clean(path),)).fetchone()
        if not row:
            return {"found": False}
        return {"found": True, "item_id": row[0], "drive_id": row[1], "path": row[2], "name": row[3], "matter_id": matter_root_of(conn, row[2])}


def plan_move(source: str, target: str, *, db_path: Any = None) -> dict[str, Any]:
    from onboarding.pipeline import billed

    src, dst = _clean(source), _clean(target)
    plan: dict[str, Any] = {"ok": False, "why": "", "source": src, "target": dst, "matter_id": ""}
    if not src or not dst or src.lower() == dst.lower():
        plan["why"] = "a source and a different target are required"
        return plan
    exists = "SELECT 1 FROM onedrive_items WHERE path = ? COLLATE NOCASE AND deleted_at_utc IS NULL"
    with ops_db.connect(db_path) as conn:
        found = conn.execute(exists + " LIMIT 1", (src,)).fetchone()
        clash = conn.execute(exists + " LIMIT 1", (dst,)).fetchone()
        parent_path = dst.rsplit("/", 1)[0] if "/" in dst else ""
        parent = conn.execute(exists + " AND item_type = 'folder' LIMIT 1", (parent_path,)).fetchone() if parent_path else None
        plan["matter_id"] = matter_root_of(conn, src)
    if not found:
        plan["why"] = "the source is not in the OneDrive index (refresh the index, or check the path)"
    elif clash:
        plan["why"] = "something already exists at the target"
    elif not parent:
        plan["why"] = "the target's parent folder is not in the index; create it first"
    elif not graph_files.same_matter_tree(src, dst):
        plan["why"] = "only a move inside one client's matter folder is allowed here; anything else is for the owner to do by hand"
    else:
        is_billed, why = billed.is_billed(plan["matter_id"], src, dst)
        if is_billed:
            plan["why"] = billed.refusal(why)
        else:
            plan["ok"], plan["why"] = True, "allowed: one item, inside one client's folder, matter not billed"
    return plan


def apply_move(source: str, target: str, by: str, *, db_path: Any = None) -> dict[str, Any]:
    if not " ".join(str(by or "").split()):
        raise ValueError("who is moving it is required")
    plan = plan_move(source, target, db_path=db_path)
    if not plan["ok"]:
        raise ValueError(plan["why"])
    result = graph_files.move_item(plan["source"], plan["target"], graph_files.token())
    try:
        import telemetry_sqlite

        telemetry_sqlite.record_runtime_event(
            {
                "timestamp": telemetry_sqlite.utc_now_z(), "event_name": "agwu_move", "runtime_label": "agwu.mover", "model_label": "",
                "command": "agwu move", "files_read": [], "files_written": [plan["target"]],
                "metrics": {"by": by, "matter_id": plan["matter_id"], "from": plan["source"], "to": plan["target"]},
            }
        )
    except Exception:
        pass
    return {**plan, "moved": True, "item_id": str((result or {}).get("id") or "")}
