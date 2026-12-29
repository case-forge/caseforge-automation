#!/usr/bin/env python3
"Folder rename watch: a case folder, or its attendance notes / court orders folder, renamed, moved or gone."
from __future__ import annotations

import argparse
import re
import sys
import unicodedata
from pathlib import Path
from typing import Any

TOOLS_DIR = Path(__file__).resolve().parent.parent
if str(TOOLS_DIR) not in sys.path:
    sys.path.insert(0, str(TOOLS_DIR))

import graph_files
import ops_db
import robot_notices
from sql.client_name_resolver import strip_c8_tag

MATTER = "matter"
WATCHED_SUBFOLDERS = ("attendance_notes", "court_orders")
SUBFOLDER_LABEL = {"attendance_notes": "Attendance notes", "court_orders": "Court orders"}
MIN_FOLDERS_TO_TRUST = 30
MAX_INDIVIDUAL = 8
NMO_CAO = graph_files.NMO_CAO_LABEL.lower()


def ensure_tables(conn) -> None:
    conn.execute(
        "CREATE TABLE IF NOT EXISTS folder_name_seen ("
        "drive_id TEXT NOT NULL, item_id TEXT NOT NULL, kind TEXT NOT NULL, matter_id TEXT NOT NULL, "
        "name TEXT NOT NULL, code TEXT NOT NULL DEFAULT '', parent_item_id TEXT NOT NULL DEFAULT '', "
        "path TEXT NOT NULL DEFAULT '', first_seen_utc TEXT NOT NULL, last_seen_utc TEXT NOT NULL, "
        "gone_utc TEXT, PRIMARY KEY (drive_id, item_id))"
    )
    conn.execute(
        "CREATE TABLE IF NOT EXISTS folder_rename_log ("
        "log_id INTEGER PRIMARY KEY AUTOINCREMENT, seen_utc TEXT NOT NULL, kind TEXT NOT NULL, matter_id TEXT NOT NULL, "
        "drive_id TEXT NOT NULL, item_id TEXT NOT NULL, change TEXT NOT NULL, old_name TEXT, new_name TEXT, "
        "old_code TEXT, new_code TEXT, old_parent TEXT, new_parent TEXT, old_path TEXT, new_path TEXT, "
        "in_nmo_cao INTEGER NOT NULL DEFAULT 0)"
    )


def _code_of(kind: str, name: str) -> str:
    return graph_files.folder_kind(name).code if kind in WATCHED_SUBFOLDERS else ""


def _in_nmo_cao(*paths: str) -> bool:
    return any(NMO_CAO in str(p or "").lower() for p in paths)


def _live_folder_count(conn) -> int:
    return conn.execute("SELECT COUNT(*) FROM onedrive_items WHERE item_type = 'folder' AND deleted_at_utc IS NULL").fetchone()[0]


def _item(conn, drive_id: str, item_id: str):
    return conn.execute(
        "SELECT name, parent_item_id, path, deleted_at_utc FROM onedrive_items WHERE drive_id = ? AND item_id = ?",
        (drive_id, item_id),
    ).fetchone()


def _label(kind: str) -> str:
    return "Case folder" if kind == MATTER else f"{SUBFOLDER_LABEL.get(kind, kind)} folder"


def _book_parent_changed(old_path: str, new_path: str) -> bool:
    old_parent, new_parent = (str(p or "").rsplit("/", 1)[0].lower() for p in (old_path, new_path))
    return old_parent != new_parent


def _classify(kind: str, seen: dict[str, str], now_name: str, now_parent: str, now_path: str, matter_item: str) -> dict[str, Any] | None:
    "The change between what was seen and what the index says now, or None when nothing changed."
    renamed = now_name != seen["name"]
    moved = now_parent != seen["parent_item_id"]
    if not renamed and not moved:
        return None
    new_code = _code_of(kind, now_name)
    change = "renamed and moved" if renamed and moved else "renamed" if renamed else "moved"
    return {
        "change": change,
        "renamed": renamed,
        "moved": moved,
        "old_code": seen["code"],
        "new_code": new_code,
        "code_changed": renamed and new_code != seen["code"],
        "left_case_folder": kind != MATTER and now_parent != matter_item,
        "between_books": kind == MATTER and moved and _book_parent_changed(seen["path"], now_path),
    }


def _notice(kind: str, matter_id: str, seen: dict[str, str], now_name: str, verdict: dict[str, Any], nmo_cao: bool) -> tuple[str, str] | None:
    "(title, detail) for a change that needs a person to look, else None."
    label = _label(kind)
    tail = " NMO-CAO is the source of truth: nothing was changed in OneDrive." if nmo_cao else ""
    if kind != MATTER and verdict["left_case_folder"]:
        return (
            f"{label} moved out of the case folder",
            "Filing looks inside the case folder, so notes and orders will not find it until it is put back or a new one is made."
            + tail,
        )
    if kind != MATTER and verdict["code_changed"]:
        old, new = verdict["old_code"] or "none", verdict["new_code"] or "none"
        return (
            f"{label} renamed: order code {old} to {new}",
            "Filing follows the renamed folder. The order tags on the Client tab are not changed, so check they still match." + tail,
        )
    if kind == MATTER and verdict["renamed"] and not verdict["between_books"]:
        return (
            "Case folder renamed",
            "The record follows the folder by its id, so lookups carry on as normal." + tail,
        )
    return None


_SOURCE_TAG = re.compile(r"\s+-\s+.*$")
_NUMBER_PREFIX = re.compile(r"^\d{1,3}\.\s*")


def client_words(folder_name: str) -> tuple[str, ...]:
    "The client's name in a case folder's name, as lower-case words: no ``NNN.`` prefix, nothing after a spaced"
    text = unicodedata.normalize("NFKD", str(folder_name or "")).encode("ascii", "ignore").decode()
    text = _SOURCE_TAG.sub("", strip_c8_tag(_NUMBER_PREFIX.sub("", text.strip())))
    return tuple(re.findall(r"[a-z]+", text.lower()))


def _has_recognised_subfolder(conn, drive_id: str, item_id: str) -> bool:
    return any(
        graph_files.folder_kind(name).kind
        for (name,) in conn.execute(
            "SELECT name FROM onedrive_items WHERE drive_id = ? AND parent_item_id = ? AND item_type = 'folder' "
            "AND deleted_at_utc IS NULL",
            (drive_id, item_id),
        ).fetchall()
    )


def _recreated_candidates(conn, old_name: str, old_path: str, linked_ids: set[str]) -> list[dict[str, str]]:
    "Live folders with the client's name, not already linked to a matter, each marked with whether it holds a"
    words = client_words(old_name)
    if len(words) < 2:
        return []
    old_parent = str(old_path or "").rsplit("/", 1)[0].lower()
    found = []
    for item_id, drive_id, name, path in conn.execute(
        "SELECT item_id, COALESCE(drive_id, ''), name, path FROM onedrive_items WHERE item_type = 'folder' "
        "AND deleted_at_utc IS NULL AND name LIKE ? COLLATE NOCASE",
        (f"%{words[-1]}%",),
    ).fetchall():
        if str(item_id) in linked_ids or client_words(name) != words or graph_files.folder_kind(name).kind:
            continue
        found.append({
            "item_id": str(item_id), "drive_id": str(drive_id), "name": str(name), "path": str(path or ""),
            "has_subfolder": _has_recognised_subfolder(conn, str(drive_id), str(item_id)),
            "same_parent": str(path or "").rsplit("/", 1)[0].lower() == old_parent,
        })
    return found


def _pick_recreated(candidates: list[dict[str, str]]) -> dict[str, str] | None:
    "The one clear match, or None. Folders holding a recognised subfolder outrank empty ones; failing that,"
    pool = [c for c in candidates if c["has_subfolder"]] or candidates
    if len(pool) == 1:
        return pool[0]
    same_parent = [c for c in pool if c["same_parent"]]
    return same_parent[0] if len(same_parent) == 1 else None


def relink_recreated(conn, now: str, notices: list[tuple[str, str, str, str]]) -> int:
    "Re-link each matter record whose case folder id is gone from the index to the same client's recreated"
    roots = conn.execute(
        "SELECT matter_id, COALESCE(drive_id, ''), folder_item_id, COALESCE(folder_path, '') FROM matter_onedrive_roots "
        "WHERE COALESCE(folder_item_id, '') <> ''"
    ).fetchall()
    linked_ids = {str(r[2]) for r in roots}
    relinked = 0
    for matter_id, drive_id, item_id, old_path in roots:
        row = _item(conn, drive_id, item_id)
        if row is not None and not row[3]:
            continue
        old_name = str(old_path).rsplit("/", 1)[-1] or (str(row[0]) if row else "")
        candidates = _recreated_candidates(conn, old_name, old_path, linked_ids)
        chosen = _pick_recreated(candidates)
        if chosen is None:
            how = f"{len(candidates)} folders look like it" if candidates else "no folder by that name was found"
            notices.append((
                f"folder_relink:{matter_id}:{item_id}", str(matter_id), "Case folder record points at a folder that is gone",
                f"The folder {old_name!r} is not in the index and {how}, so the record was not changed. "
                "Re-link it by hand once the right folder is known.",
            ))
            continue
        conn.execute(
            "UPDATE matter_onedrive_roots SET drive_id = ?, folder_item_id = ?, folder_path = ?, verified_at = ?, updated_utc = ? "
            "WHERE matter_id = ?",
            (chosen["drive_id"] or drive_id, chosen["item_id"], chosen["path"], now, now, str(matter_id)),
        )
        _log(conn, now, MATTER, str(matter_id), chosen["drive_id"] or drive_id, chosen["item_id"], "recreated",
             old_name, chosen["name"], "", "", "", "", str(old_path), chosen["path"])
        linked_ids.discard(str(item_id))
        linked_ids.add(chosen["item_id"])
        relinked += 1
    return relinked


def run(*, db_path: str | Path | None = None) -> dict[str, Any]:
    "One pass over every watched folder. Never raises for a data problem: returns what it did."
    summary: dict[str, Any] = {"changes": 0, "raised": 0, "tracked": 0, "relinked": 0}
    notices: list[tuple[str, str, str, str]] = []
    now = ops_db.utc_now_z()
    with ops_db.connect(db_path) as conn:
        ensure_tables(conn)
        if _live_folder_count(conn) < MIN_FOLDERS_TO_TRUST:
            return {**summary, "skipped": "the folder index looks partial"}
        summary["relinked"] = relink_recreated(conn, now, notices)
        summary["changes"] += summary["relinked"]
        roots = conn.execute(
            "SELECT matter_id, COALESCE(drive_id, ''), folder_item_id FROM matter_onedrive_roots "
            "WHERE COALESCE(folder_item_id, '') <> ''"
        ).fetchall()
        matter_item = {str(m): (str(d), str(i)) for m, d, i in roots}

        seen_rows = {
            (r[0], r[1]): {"kind": r[2], "matter_id": r[3], "name": r[4], "code": r[5], "parent_item_id": r[6], "path": r[7], "gone": r[8]}
            for r in conn.execute(
                "SELECT drive_id, item_id, kind, matter_id, name, code, parent_item_id, path, gone_utc FROM folder_name_seen"
            ).fetchall()
        }

        inserted: set[tuple[str, str]] = set()
        for matter_id, (drive_id, item_id) in matter_item.items():
            row = _item(conn, drive_id, item_id)
            if row is None or row[3]:
                continue
            candidates = [(MATTER, drive_id, item_id, row[0], row[1], row[2])]
            for c_id, c_name, c_parent, c_path in conn.execute(
                "SELECT item_id, name, parent_item_id, path FROM onedrive_items WHERE drive_id = ? AND parent_item_id = ? "
                "AND item_type = 'folder' AND deleted_at_utc IS NULL",
                (drive_id, item_id),
            ).fetchall():
                sub = graph_files.folder_kind(c_name).kind
                if sub in WATCHED_SUBFOLDERS:
                    candidates.append((sub, drive_id, c_id, c_name, c_parent, c_path))
            for kind, d, i, name, parent, path in candidates:
                if (d, i) not in seen_rows and (d, i) not in inserted:
                    inserted.add((d, i))
                    conn.execute(
                        "INSERT INTO folder_name_seen (drive_id, item_id, kind, matter_id, name, code, parent_item_id, path, "
                        "first_seen_utc, last_seen_utc) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
                        (d, i, kind, matter_id, name, _code_of(kind, name), parent or "", path or "", now, now),
                    )

        for (drive_id, item_id), seen in seen_rows.items():
            kind, matter_id = seen["kind"], seen["matter_id"]
            current = _item(conn, drive_id, item_id)
            gone = current is None or bool(current[3])
            if gone:
                if seen["gone"]:
                    continue
                matter_here = matter_item.get(matter_id)
                matter_row = _item(conn, *matter_here) if matter_here else None
                conn.execute("UPDATE folder_name_seen SET gone_utc = ? WHERE drive_id = ? AND item_id = ?", (now, drive_id, item_id))
                _log(conn, now, kind, matter_id, drive_id, item_id, "gone", seen["name"], "", seen["code"], "", seen["parent_item_id"], "", seen["path"], "")
                summary["changes"] += 1
                if kind != MATTER and matter_row is not None and not matter_row[3]:
                    notices.append((
                        f"folder_gone:{item_id}", matter_id,
                        f"{_label(kind)} no longer in the case folder",
                        "It was deleted or moved out of reach. Filing will not find it until one is put back." + (
                            " NMO-CAO is the source of truth: nothing was changed in OneDrive." if _in_nmo_cao(seen["path"]) else ""),
                    ))
                continue
            name, parent, path = str(current[0] or ""), str(current[1] or ""), str(current[2] or "")
            matter_here = matter_item.get(matter_id, ("", ""))
            verdict = _classify(kind, seen, name, parent, path, matter_here[1])
            if seen["gone"]:
                conn.execute("UPDATE folder_name_seen SET gone_utc = NULL WHERE drive_id = ? AND item_id = ?", (drive_id, item_id))
            if verdict is None:
                continue
            nmo = _in_nmo_cao(seen["path"], path)
            _log(conn, now, kind, matter_id, drive_id, item_id, verdict["change"], seen["name"], name, verdict["old_code"],
                 verdict["new_code"], seen["parent_item_id"], parent, seen["path"], path, nmo)
            conn.execute(
                "UPDATE folder_name_seen SET name = ?, code = ?, parent_item_id = ?, path = ?, last_seen_utc = ? "
                "WHERE drive_id = ? AND item_id = ?",
                (name, verdict["new_code"], parent, path, now, drive_id, item_id),
            )
            summary["changes"] += 1
            wording = _notice(kind, matter_id, seen, name, verdict, nmo)
            if wording:
                notices.append((f"folder_rename:{item_id}:{name.lower()}|{parent}", matter_id, *wording))
        summary["tracked"] = conn.execute("SELECT COUNT(*) FROM folder_name_seen WHERE gone_utc IS NULL").fetchone()[0]
        conn.commit()

    if len(notices) > MAX_INDIVIDUAL:
        robot_notices.add(
            "folder_renamed_many",
            f"{len(notices)} case folders were renamed or moved",
            "Several folders changed at once (a book handed over or re-indexed). Run: python3 tools/agwu/folder_rename_watch.py log",
            dedupe_key=f"folder_renamed_many:{now[:13]}",
            db_path=db_path,
        )
        summary["raised"] = 1
        return summary
    for dedupe, matter_id, title, detail in notices:
        robot_notices.add("folder_renamed", title, detail, matter_id=matter_id, dedupe_key=dedupe, db_path=db_path)
        summary["raised"] += 1
    return summary


def _log(conn, now: str, kind: str, matter_id: str, drive_id: str, item_id: str, change: str, old_name: str, new_name: str,
         old_code: str, new_code: str, old_parent: str, new_parent: str, old_path: str, new_path: str, nmo: Any = None) -> None:
    flag = 1 if (nmo if nmo not in (None, "") else _in_nmo_cao(old_path, new_path)) else 0
    conn.execute(
        "INSERT INTO folder_rename_log (seen_utc, kind, matter_id, drive_id, item_id, change, old_name, new_name, old_code, new_code, "
        "old_parent, new_parent, old_path, new_path, in_nmo_cao) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
        (now, kind, matter_id, drive_id, item_id, change, old_name, new_name, old_code, new_code, old_parent, new_parent, old_path, new_path, flag),
    )


def recent(*, limit: int = 20, db_path: str | Path | None = None) -> list[dict[str, Any]]:
    "The newest changes, newest first."
    with ops_db.connect(db_path) as conn:
        ensure_tables(conn)
        conn.row_factory = None
        cols = ("seen_utc", "kind", "matter_id", "change", "old_name", "new_name", "old_code", "new_code", "in_nmo_cao")
        rows = conn.execute(f"SELECT {', '.join(cols)} FROM folder_rename_log ORDER BY log_id DESC LIMIT ?", (int(limit),)).fetchall()
    return [dict(zip(cols, r)) for r in rows]


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("command", choices=["run", "log"])
    args = parser.parse_args(argv)
    if args.command == "run":
        print(run())
        return 0
    for row in recent():
        print(
            f"{row['seen_utc']}  matter {row['matter_id']}  {row['kind']} {row['change']}: "
            f"{row['old_name']!r} -> {row['new_name']!r}  code {row['old_code'] or '-'} -> {row['new_code'] or '-'}"
        )
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
