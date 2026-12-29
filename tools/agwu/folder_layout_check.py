#!/usr/bin/env python3
"Folder layout self-check: a case folder layout the recogniser does not know, before notes go astray."
from __future__ import annotations

import argparse
import re
import sys
from collections import defaultdict
from pathlib import Path
from typing import Any

TOOLS_DIR = Path(__file__).resolve().parent.parent
if str(TOOLS_DIR) not in sys.path:
    sys.path.insert(0, str(TOOLS_DIR))

import graph_files
import ops_db
import robot_notices

KIND = "folder_layout"
OPS_CHANGE_LOG_EXCLUDED = {"folder_layout_seen": "the baseline of subfolder names already seen: a record kept by this check itself, not client data a person edits"}
MIN_FOLDERS_TO_TRUST = 30
MAX_INDIVIDUAL = 8
SAMPLE_MATTERS = 3


def ensure_tables(conn) -> None:
    conn.execute(
        "CREATE TABLE IF NOT EXISTS folder_layout_seen (name_key TEXT PRIMARY KEY, name TEXT NOT NULL, first_seen_utc TEXT NOT NULL)"
    )


def _name_key(name: str) -> str:
    return re.sub(r"[^a-z0-9]+", " ", str(name or "").lower()).strip()


def is_attendance_folder(name: str) -> bool:
    "A subfolder that is the client's attendance notes folder, by the shared recogniser or its own word."
    return graph_files.folder_kind(name).kind == "attendance_notes" or "attendance" in str(name or "").lower()


def _live_case_folders(conn) -> list[tuple[str, str, str, str]]:
    "``(matter_id, drive_id, item_id, path)`` of each linked case folder that is in the index and not concluded."
    rows = conn.execute(
        "SELECT r.matter_id, COALESCE(r.drive_id, ''), r.folder_item_id, COALESCE(i.path, '') FROM matter_onedrive_roots r "
        "JOIN onedrive_items i ON i.drive_id = COALESCE(r.drive_id, '') AND i.item_id = r.folder_item_id "
        "WHERE COALESCE(r.folder_item_id, '') <> '' AND i.deleted_at_utc IS NULL"
    ).fetchall()
    return [(str(m), str(d), str(i), str(p)) for m, d, i, p in rows if "concluded" not in str(p).lower()]


def run(*, db_path: str | Path | None = None) -> dict[str, Any]:
    "One pass over the live case folders. Never raises for a data problem: returns what it did."
    summary: dict[str, Any] = {"cases": 0, "new_names": 0, "no_attendance": 0, "raised": 0}
    notices: list[tuple[str, str, str, str]] = []
    now = ops_db.utc_now_z()
    with ops_db.connect(db_path) as conn:
        ensure_tables(conn)
        if conn.execute("SELECT COUNT(*) FROM onedrive_items WHERE item_type = 'folder' AND deleted_at_utc IS NULL").fetchone()[0] < MIN_FOLDERS_TO_TRUST:
            return {**summary, "skipped": "the folder index looks partial"}
        first_run = conn.execute("SELECT COUNT(*) FROM folder_layout_seen").fetchone()[0] == 0
        known = {r[0] for r in conn.execute("SELECT name_key FROM folder_layout_seen").fetchall()}
        unknown_in: dict[str, dict[str, Any]] = defaultdict(lambda: {"name": "", "matters": []})
        no_attendance: list[str] = []
        ok_matters: list[str] = []
        for matter_id, drive_id, item_id, _path in _live_case_folders(conn):
            names = [
                str(n) for (n,) in conn.execute(
                    "SELECT name FROM onedrive_items WHERE drive_id = ? AND parent_item_id = ? AND item_type = 'folder' "
                    "AND deleted_at_utc IS NULL", (drive_id, item_id),
                ).fetchall()
            ]
            summary["cases"] += 1
            for name in names:
                if not graph_files.folder_kind(name):
                    entry = unknown_in[_name_key(name)]
                    entry["name"] = entry["name"] or name
                    entry["matters"].append(matter_id)
            laid_out = any(graph_files.folder_kind(n).kind for n in names)
            if laid_out and not any(is_attendance_folder(n) for n in names):
                no_attendance.append(matter_id)
            else:
                ok_matters.append(matter_id)
        for key, entry in unknown_in.items():
            if key and key not in known:
                conn.execute("INSERT OR IGNORE INTO folder_layout_seen (name_key, name, first_seen_utc) VALUES (?, ?, ?)", (key, entry["name"], now))
                if not first_run:
                    summary["new_names"] += 1
                    shown = ", ".join(sorted(set(entry["matters"]))[:SAMPLE_MATTERS])
                    notices.append((
                        f"folder_layout_name:{key}", "",
                        f"A folder layout the recogniser does not know: {entry['name']!r}",
                        f"Found in {len(entry['matters'])} case folder(s), for example matter {shown}. "
                        "Teach graph_files.folder_kind this spelling, or ignore it if it is not a client folder.",
                    ))
        conn.commit()
    for matter_id in no_attendance:
        summary["no_attendance"] += 1
        notices.append((
            f"folder_layout_no_attendance:{matter_id}", matter_id, "Case folder has no attendance notes folder",
            "Its folders are laid out but none is an attendance notes folder, so attendance notes will go to Unsorted. "
            "Name one the recogniser knows, or teach it this layout.",
        ))
    for matter_id in ok_matters:
        robot_notices.resolve(f"folder_layout_no_attendance:{matter_id}", db_path=db_path)

    if len(notices) > MAX_INDIVIDUAL:
        robot_notices.add(
            KIND, f"{len(notices)} folder layouts need a look",
            "Several case folders have a layout the recogniser does not know, or no attendance notes folder "
            "(a handover or re-index?). Run: python3 tools/agwu/folder_layout_check.py run",
            dedupe_key=f"folder_layout_many:{now[:10]}", db_path=db_path,
        )
        summary["raised"] = 1
        return summary
    for dedupe, matter_id, title, detail in notices:
        robot_notices.add(KIND, title, detail, matter_id=matter_id, dedupe_key=dedupe, db_path=db_path)
        summary["raised"] += 1
    return summary


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("command", choices=["run"])
    parser.parse_args(argv)
    print(run())
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
