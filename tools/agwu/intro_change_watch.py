#!/usr/bin/env python3
"Intro change watch: an updated or extra referral intro saved into a case folder, noticed after every index refresh."
from __future__ import annotations

import argparse
import sys
from pathlib import Path
from typing import Any

TOOLS_DIR = Path(__file__).resolve().parent.parent
if str(TOOLS_DIR) not in sys.path:
    sys.path.insert(0, str(TOOLS_DIR))

import ops_db
import robot_notices

KIND = "intro_changed"
OPS_CHANGE_LOG_EXCLUDED = {"intro_seen": "what this watch last saw of each intro file: a record kept by the check itself, not client data a person edits"}
MIN_FOLDERS_TO_TRUST = 30
SKIPPED_PATH_PARTS = ("concluded",)
MAX_INDIVIDUAL = 8


def ensure_tables(conn) -> None:
    conn.execute(
        "CREATE TABLE IF NOT EXISTS intro_seen (matter_id TEXT NOT NULL, item_id TEXT NOT NULL, modified_utc TEXT, "
        "size_bytes INTEGER, first_seen_utc TEXT NOT NULL, PRIMARY KEY (matter_id, item_id))"
    )


def _live_case_folders(conn) -> list[tuple[str, str]]:
    "``(matter_id, path)`` of each linked case folder that is in the index and live."
    rows = conn.execute(
        "SELECT r.matter_id, COALESCE(i.path, '') FROM matter_onedrive_roots r "
        "JOIN onedrive_items i ON i.drive_id = COALESCE(r.drive_id, '') AND i.item_id = r.folder_item_id "
        "WHERE COALESCE(r.folder_item_id, '') <> '' AND i.deleted_at_utc IS NULL"
    ).fetchall()
    return [(str(m), str(p)) for m, p in rows if p and not any(part in str(p).lower() for part in SKIPPED_PATH_PARTS)]


def _intro_files(conn, case_path: str) -> list[tuple[str, str | None, int | None]]:
    "``(item_id, modified_utc, size_bytes)`` of each intro PDF under a case folder."
    like = case_path.replace("\\", "\\\\").replace("%", "\\%").replace("_", "\\_") + "/%"
    return [
        (str(i), m, s) for i, m, s in conn.execute(
            "SELECT item_id, modified_utc, size_bytes FROM onedrive_items WHERE item_type = 'file' AND deleted_at_utc IS NULL "
            "AND path LIKE ? ESCAPE '\\' AND name_normalised LIKE '%intro%' AND name_normalised LIKE '%.pdf'", (like,),
        ).fetchall()
    ]


def run(*, db_path: str | Path | None = None) -> dict[str, Any]:
    "One pass over the live case folders. Never raises for a data problem: returns what it did."
    summary: dict[str, Any] = {"cases": 0, "changed": 0, "added": 0, "raised": 0}
    notices: list[tuple[str, str, str, str]] = []
    now = ops_db.utc_now_z()
    with ops_db.connect(db_path) as conn:
        ensure_tables(conn)
        if conn.execute("SELECT COUNT(*) FROM onedrive_items WHERE item_type = 'folder' AND deleted_at_utc IS NULL").fetchone()[0] < MIN_FOLDERS_TO_TRUST:
            return {**summary, "skipped": "the folder index looks partial"}
        first_run = conn.execute("SELECT COUNT(*) FROM intro_seen").fetchone()[0] == 0
        for matter_id, case_path in _live_case_folders(conn):
            summary["cases"] += 1
            seen = {
                str(i): (m, s) for i, m, s in conn.execute(
                    "SELECT item_id, modified_utc, size_bytes FROM intro_seen WHERE matter_id = ?", (matter_id,),
                ).fetchall()
            }
            for item_id, modified, size in _intro_files(conn, case_path):
                if item_id in seen:
                    if seen[item_id] == (modified, size):
                        continue
                    conn.execute("UPDATE intro_seen SET modified_utc = ?, size_bytes = ? WHERE matter_id = ? AND item_id = ?", (modified, size, matter_id, item_id))
                    if first_run:
                        continue
                    summary["changed"] += 1
                    notices.append((
                        f"intro_changed:{matter_id}:{item_id}:{modified}", matter_id, "An intro was updated in a case folder",
                        "An intro PDF in this matter's folder has been replaced or edited since it was last seen. Check it against the "
                        "client record; the intake refresh reads new details in (production job).",
                    ))
                    continue
                conn.execute("INSERT INTO intro_seen (matter_id, item_id, modified_utc, size_bytes, first_seen_utc) VALUES (?, ?, ?, ?, ?)", (matter_id, item_id, modified, size, now))
                if first_run or not seen:
                    continue
                summary["added"] += 1
                notices.append((
                    f"intro_added:{matter_id}:{item_id}", matter_id, "A further intro was added to a case folder",
                    "This matter already had an intro and another has been saved beside it. Check it against the client record; "
                    "the intake refresh reads new details in (production job).",
                ))
        conn.commit()

    if len(notices) > MAX_INDIVIDUAL:
        robot_notices.add(
            KIND, f"{len(notices)} intros changed or added",
            "Several case folders have a changed or extra intro (a handover or re-index?). Run: python3 tools/agwu/intro_change_watch.py run",
            dedupe_key=f"intro_many:{now[:10]}", db_path=db_path,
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
