#!/usr/bin/env python3

import argparse
import json
import math
import os
import re
import sys
import time
import urllib.error
import urllib.parse
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Any

sys.path.insert(0, str(Path(__file__).parent))
from graph_files import token, graph_json, require_env, shared_drive_id, metadata as graph_item_metadata, _reset_token_cache
import ops_db
import firm_profile

INDEX_PATH = Path("artifacts/onedrive-index.json")
DELTA_PATH = Path("artifacts/onedrive-index-delta.json")
DEFAULT_JSON_FALLBACK_MAX_AGE_HOURS = 72
DEFAULT_HOT_HOURS = 24
DEFAULT_HOT_MIN_CHANGES = 3
DEFAULT_HOT_LIMIT = 10
HOT_REFRESH_EXCLUDED_FOLDER_PATTERNS = [
    re.compile(r"\bconcluded\b", re.IGNORECASE),
    re.compile(r"\bcompleted(?:\s+cases?)?\b", re.IGNORECASE),
    re.compile(r"\bclosed\b", re.IGNORECASE),
    re.compile(r"\barchiv(?:e|ed)\b", re.IGNORECASE),
    re.compile(r"\b(?:20|30)\d{2}\b.*\b(?:concluded|closed|completed|archiv(?:e|ed))\b", re.IGNORECASE),
]

LIVE_BASE = firm_profile.load_profile().library_root
_CLOSED_PARENT, _, CLOSE_ROOT = firm_profile.load_profile().closed_library_root.rpartition("/")

ROOTS = list(firm_profile.load_profile().folder_books)

EXTRA_ROOTS: dict[str, str] = {
    CLOSE_ROOT: _CLOSED_PARENT,
    **firm_profile.load_profile().index_extra_roots,
}
ON_DEMAND_ROOTS = frozenset(firm_profile.load_profile().index_on_demand_books)
FULL_ROOTS = tuple(firm_profile.load_profile().index_full_books)
HIGH_PRIORITY_ROOTS = tuple(firm_profile.load_profile().index_high_priority_books)
SPLIT_ROOTS = tuple(firm_profile.load_profile().index_split_books)
ROLLING_PERCENT = firm_profile.load_profile().index_rolling_percent
DISCOVER_UNDER = tuple(firm_profile.load_profile().index_discover_under)


def _utc_now_z() -> str:
    return datetime.now(timezone.utc).isoformat().replace("+00:00", "Z")


def _parse_utc(value: str) -> datetime | None:
    text = str(value or "").strip()
    if not text:
        return None
    if text.endswith("Z"):
        text = text[:-1] + "+00:00"
    try:
        parsed = datetime.fromisoformat(text)
    except ValueError:
        return None
    if parsed.tzinfo is None:
        return parsed.replace(tzinfo=timezone.utc)
    return parsed.astimezone(timezone.utc)


def _json_fallback_max_age_hours() -> int:
    raw = os.getenv("CASEFORGE_ONEDRIVE_INDEX_JSON_MAX_AGE_HOURS", "").strip()
    if not raw:
        return DEFAULT_JSON_FALLBACK_MAX_AGE_HOURS
    try:
        return max(1, int(raw))
    except ValueError:
        return DEFAULT_JSON_FALLBACK_MAX_AGE_HOURS


def _normalise_tokens(value: str) -> list[str]:
    text = str(value or "").replace("\\", "/").lower()
    text = text.replace("’", "'")
    return re.findall(r"[a-z0-9]+", text)


def _root_from_path(path: str) -> str:
    cleaned = ops_db.normalise_graph_path(path)
    marker = f"{LIVE_BASE}/"
    if not cleaned.startswith(marker):
        return ""
    rest = cleaned[len(marker):]
    return rest.split("/", 1)[0] if rest else ""


def _matter_folder_from_path(path: str) -> str:
    cleaned = ops_db.normalise_graph_path(path)
    marker = f"{LIVE_BASE}/"
    if not cleaned.startswith(marker):
        return ""
    parts = [part for part in cleaned[len(marker):].split("/") if part]
    if len(parts) < 2 or parts[0] not in ROOTS:
        return ""
    return f"{LIVE_BASE}/{parts[0]}/{parts[1]}"


def _matter_folder_name(path: str) -> str:
    cleaned = ops_db.normalise_graph_path(path)
    marker = f"{LIVE_BASE}/"
    if not cleaned.startswith(marker):
        return ""
    parts = [part for part in cleaned[len(marker):].split("/") if part]
    return parts[1] if len(parts) >= 2 else ""


def _is_hot_matter_folder_excluded(path: str) -> bool:
    name = _matter_folder_name(path)
    return bool(name and any(pattern.search(name) for pattern in HOT_REFRESH_EXCLUDED_FOLDER_PATTERNS))


def _is_active_matter(row: dict) -> bool:
    closed = str(row.get("closed_at") or "").strip()
    return not closed


def _top_level_live_folders(items: list[dict]) -> list[dict]:
    folders: list[dict] = []
    marker = f"{LIVE_BASE}/"
    for item in items:
        if item.get("type") != "folder" or item.get("deleted_at_utc"):
            continue
        path = ops_db.normalise_graph_path(str(item.get("path") or ""))
        if not path.startswith(marker):
            continue
        rest = path[len(marker):]
        parts = [part for part in rest.split("/") if part]
        if len(parts) != 2 or parts[0] not in ROOTS:
            continue
        folders.append({**item, "path": path})
    return folders


MAX_ARCHIVE_NESTING = 5
STANDARD_ARCHIVE_DEPTH = 3


def _archived_matter_folders(items: list[dict]) -> list[dict]:
    folders: list[dict] = []
    marker = f"{LIVE_BASE}/"
    for item in items:
        if item.get("type") != "folder" or item.get("deleted_at_utc"):
            continue
        path = ops_db.normalise_graph_path(str(item.get("path") or ""))
        if not path.startswith(marker):
            continue
        rest = path[len(marker):]
        parts = [part for part in rest.split("/") if part]
        if not 3 <= len(parts) <= MAX_ARCHIVE_NESTING or parts[0] not in ROOTS:
            continue
        if not any(
            pattern.search(segment) for segment in parts[1:-1] for pattern in HOT_REFRESH_EXCLUDED_FOLDER_PATTERNS
        ):
            continue
        folders.append({**item, "path": path, "archive_depth": len(parts)})
    return folders


def _matter_folder_name_match(canonical_name: str, folder_name: str) -> bool:
    matter_tokens = _normalise_tokens(canonical_name)
    folder_tokens = _normalise_tokens(folder_name)
    if len(matter_tokens) < 2 or len(folder_tokens) < 2:
        return False
    first = matter_tokens[0]
    last = matter_tokens[-1]
    if folder_tokens[0] != first:
        return False
    try:
        last_pos = folder_tokens.index(last, 1)
    except ValueError:
        return False
    return last_pos <= min(len(matter_tokens), 3)



def plan_live_matter_folder_reconcile(matter_rows: list[dict], index_items: list[dict]) -> list[dict]:
    folders = _top_level_live_folders(index_items) + _archived_matter_folders(index_items)
    folders_by_path = {ops_db.normalise_graph_path(str(item.get("path") or "")).lower(): item for item in folders}
    recorded_by: dict[str, set[str]] = {}
    for other in matter_rows:
        other_path = ops_db.normalise_graph_path(str(other.get("live_matter_folder") or "")).lower()
        if other_path:
            recorded_by.setdefault(other_path, set()).add(str(other.get("matter_id") or "").strip())
    plans: list[dict] = []
    for row in matter_rows:
        matter_id = str(row.get("matter_id") or "").strip()
        canonical_name = str(row.get("canonical_name") or "").strip()
        current_path = ops_db.normalise_graph_path(str(row.get("live_matter_folder") or ""))
        if not matter_id or not canonical_name or not _is_active_matter(row):
            continue
        if current_path and current_path.lower() in folders_by_path:
            continue
        candidates = (
            folders
            if current_path
            else [item for item in folders if int(item.get("archive_depth") or 0) <= STANDARD_ARCHIVE_DEPTH]
        )
        candidates = [
            item for item in candidates
            if not (recorded_by.get(ops_db.normalise_graph_path(str(item.get("path") or "")).lower(), set()) - {matter_id})
        ]
        matches = [item for item in candidates if _matter_folder_name_match(canonical_name, str(item.get("name") or ""))]
        unique_paths = {ops_db.normalise_graph_path(str(item.get("path") or "")).lower() for item in matches}
        if len(matches) != 1 or len(unique_paths) != 1:
            continue
        match = matches[0]
        new_path = ops_db.normalise_graph_path(str(match.get("path") or ""))
        if not new_path or new_path == current_path:
            continue
        plans.append(
            {
                "matter_id": matter_id,
                "canonical_name": canonical_name,
                "old_live_matter_folder": current_path,
                "new_live_matter_folder": new_path,
                "drive_id": str(match.get("drive_id") or ""),
                "folder_item_id": str(match.get("item_id") or ""),
                "root_name": str(match.get("root_name") or ops_db.root_name_from_path(new_path)),
                "source": "graph_index.reconcile",
            }
        )
    return plans


def plan_folder_moves_by_id(matter_rows: list[dict], root_ids: dict[str, dict], index_items: list[dict]) -> list[dict]:
    by_id = {
        (str(item.get("drive_id") or ""), str(item.get("item_id") or "")): item
        for item in _top_level_live_folders(index_items) + _archived_matter_folders(index_items)
        if item.get("item_id")
    }
    plans: list[dict] = []
    for row in matter_rows:
        matter_id = str(row.get("matter_id") or "").strip()
        current_path = ops_db.normalise_graph_path(str(row.get("live_matter_folder") or ""))
        root = root_ids.get(matter_id) or {}
        item_id = str(root.get("folder_item_id") or "")
        if not matter_id or not current_path or not item_id or not _is_active_matter(row):
            continue
        match = by_id.get((str(root.get("drive_id") or ""), item_id)) or next(
            (item for (drive, iid), item in by_id.items() if iid == item_id and not root.get("drive_id")), None
        )
        if not match:
            continue
        new_path = ops_db.normalise_graph_path(str(match.get("path") or ""))
        if not new_path or new_path.lower() == current_path.lower():
            continue
        plans.append(
            {
                "matter_id": matter_id,
                "canonical_name": str(row.get("canonical_name") or ""),
                "old_live_matter_folder": current_path,
                "new_live_matter_folder": new_path,
                "drive_id": str(match.get("drive_id") or ""),
                "folder_item_id": item_id,
                "root_name": str(match.get("root_name") or ops_db.root_name_from_path(new_path)),
                "source": "graph_index.reconcile_by_id",
            }
        )
    return plans


def _load_root_ids() -> dict[str, dict]:
    try:
        with ops_db.connect() as conn:
            rows = conn.execute(
                "SELECT matter_id, drive_id, folder_item_id FROM matter_onedrive_roots WHERE COALESCE(folder_item_id, '') <> ''"
            ).fetchall()
    except Exception:
        return {}
    return {str(r[0]): {"drive_id": str(r[1] or ""), "folder_item_id": str(r[2] or "")} for r in rows}


def _load_sql_matter_rows() -> list[dict]:
    import clientdb_sql

    with clientdb_sql.get_connection() as conn:
        cursor = conn.cursor()
        cursor.execute(
            """
            SELECT matter_id, canonical_name, live_matter_folder, closed_at
            FROM matters
            WHERE COALESCE(canonical_name, '') <> ''
            """
        )
        cols = [col[0] for col in cursor.description]
        return [dict(zip(cols, row)) for row in cursor.fetchall()]


def _record_move(plan: dict) -> bool:
    try:
        from vergil import client_edits

        out = client_edits.record_folder_move(
            matter_id=plan["matter_id"],
            old_path=plan["old_live_matter_folder"],
            new_path=plan["new_live_matter_folder"],
            edited_by="graph_index.reconcile",
            note="Folder found at a new location by the index reconcile",
        )
        return bool(out.get("applied"))
    except Exception:
        return False


def _apply_sql_reconcile_plan(plans: list[dict]) -> int:
    if not plans:
        return 0
    import clientdb_sql

    applied: list[dict] = []
    now = _utc_now_z()
    recorded = [plan for plan in plans if plan["old_live_matter_folder"] and _record_move(plan)]
    applied.extend(recorded)
    plans = [plan for plan in plans if plan not in recorded]
    with clientdb_sql.get_connection() as conn:
        cursor = conn.cursor()
        for plan in plans:
            cursor.execute(
                """
                UPDATE matters
                SET live_matter_folder = ?, updated_utc = ?
                WHERE matter_id = ?
                  AND (
                    COALESCE(live_matter_folder, '') = ''
                    OR COALESCE(live_matter_folder, '') = ?
                  )
                """,
                (
                    plan["new_live_matter_folder"],
                    now,
                    plan["matter_id"],
                    plan["old_live_matter_folder"],
                ),
            )
            rowcount = int(getattr(cursor, "rowcount", 1) if getattr(cursor, "rowcount", -1) != -1 else 1)
            if rowcount > 0:
                applied.append(plan)
    for plan in applied:
        ops_db.upsert_matter_onedrive_root(
            matter_id=plan["matter_id"],
            folder_item_id=plan["folder_item_id"],
            drive_id=plan["drive_id"],
            folder_path=plan["new_live_matter_folder"],
            root_name=plan["root_name"],
            source=plan["source"],
            verified_at=now,
        )
    return len(applied)


def _record_reconcile_event(status: str, summary: dict) -> None:
    try:
        from telemetry_sqlite import record_runtime_event

        record_runtime_event(
            {
                "timestamp": _utc_now_z(),
                "event_name": "graph_index_sql_live_folder_reconcile",
                "runtime_label": "graph-index",
                "model_label": "",
                "command": "python3 tools/graph_index.py refresh",
                "files_read": ["ops/caseforge-ops.sqlite3", "clients/caseforge-clientdb.sqlite"],
                "files_written": ["ops/caseforge-ops.sqlite3", "clients/caseforge-clientdb.sqlite"],
                "sections_skipped": [] if status == "success" else ["sql_live_folder_reconcile"],
                "metrics": {"status": status, **summary},
            }
        )
    except Exception:
        pass


APPLY = "apply"
KEPT_LIVE_PATH = "kept_live_path"
CANDIDATE_GONE = "candidate_gone"
UNVERIFIED = "unverified"


def live_folder_state(path: str) -> str:
    try:
        item = graph_item_metadata(path, token())
    except urllib.error.HTTPError as exc:
        return "missing" if exc.code == 404 else "unknown"
    except Exception:
        return "unknown"
    return "folder" if isinstance(item, dict) and "folder" in item else "unknown"


def _reconcile_verdict(plan: dict) -> str:
    old_path = plan.get("old_live_matter_folder") or ""
    if old_path:
        old_state = live_folder_state(old_path)
        if old_state != "missing":
            return KEPT_LIVE_PATH if old_state == "folder" else UNVERIFIED
    new_state = live_folder_state(plan.get("new_live_matter_folder") or "")
    if new_state == "folder":
        return APPLY
    return CANDIDATE_GONE if new_state == "missing" else UNVERIFIED


def _mark_stale_index_rows(plan: dict) -> bool:
    path = plan.get("new_live_matter_folder") or ""
    drive_id = plan.get("drive_id") or ""
    if not path or not drive_id:
        return False
    try:
        ops_db.reset_path_for_full_refresh(path, drive_id)
    except Exception:
        return False
    return True


def reconcile_sql_live_matter_folders(index_items: list[dict]) -> dict:
    matter_rows = _load_sql_matter_rows()
    by_id = plan_folder_moves_by_id(matter_rows, _load_root_ids(), index_items)
    moved_ids = {plan["matter_id"] for plan in by_id}
    plans = by_id + [p for p in plan_live_matter_folder_reconcile(matter_rows, index_items) if p["matter_id"] not in moved_ids]
    verdicts = [(plan, _reconcile_verdict(plan)) for plan in plans]
    verified_plans = [plan for plan, verdict in verdicts if verdict == APPLY]
    kept = [plan["matter_id"] for plan, verdict in verdicts if verdict == KEPT_LIVE_PATH]
    stale = [plan for plan, verdict in verdicts if verdict == CANDIDATE_GONE]
    for matter_id in kept:
        print(f"SQL live folder reconcile: {KEPT_LIVE_PATH} matter {matter_id}", file=sys.stderr)
    updated = _apply_sql_reconcile_plan(verified_plans)
    summary = {
        "matters_scanned": len(matter_rows),
        "updates_planned": len(plans),
        "moves_found_by_id": len(by_id),
        "updates_skipped_live_check": len(plans) - len(verified_plans),
        KEPT_LIVE_PATH: len(kept),
        CANDIDATE_GONE: len(stale),
        "stale_index_paths_marked": sum(1 for plan in stale if _mark_stale_index_rows(plan)),
        UNVERIFIED: sum(1 for _, verdict in verdicts if verdict == UNVERIFIED),
        "updates_applied": updated,
        "matter_ids": [plan["matter_id"] for plan in verified_plans[:50]],
    }
    _record_reconcile_event("success", summary)
    return summary


def stale_matter_folder_report(matter_rows: list[dict], index_items: list[dict]) -> dict:
    folder_paths = {
        ops_db.normalise_graph_path(str(item.get("path") or "")).lower()
        for item in index_items
        if item.get("type") == "folder" and not item.get("deleted_at_utc")
    }
    repairable = {str(plan["matter_id"]) for plan in plan_live_matter_folder_reconcile(matter_rows, index_items)}
    repair_ids: list[str] = []
    review_ids: list[str] = []
    review_by_root: dict[str, int] = {}
    for row in matter_rows:
        matter_id = str(row.get("matter_id") or "").strip()
        current = ops_db.normalise_graph_path(str(row.get("live_matter_folder") or ""))
        if not matter_id or not current or not _is_active_matter(row) or current.lower() in folder_paths:
            continue
        if matter_id in repairable:
            repair_ids.append(matter_id)
            continue
        review_ids.append(matter_id)
        root = _root_from_path(current) or "(outside the live roots)"
        review_by_root[root] = review_by_root.get(root, 0) + 1
    return {
        "stale_total": len(repair_ids) + len(review_ids),
        "auto_repairable": len(repair_ids),
        "needs_review": len(review_ids),
        "needs_review_by_root": review_by_root,
        "auto_repairable_matter_ids": sorted(repair_ids),
        "needs_review_matter_ids": sorted(review_ids),
    }


def cmd_stale_folders() -> int:
    report = stale_matter_folder_report(_load_sql_matter_rows(), ops_db.list_onedrive_folders())
    print(f"active matters with a recorded folder missing from the index: {report['stale_total']}")
    print(f"  repaired automatically on the next refresh: {report['auto_repairable']} {report['auto_repairable_matter_ids']}")
    print(f"  need review: {report['needs_review']} {report['needs_review_matter_ids']}")
    for root, count in sorted(report["needs_review_by_root"].items()):
        print(f"    {root}: {count}")
    return 0



CLOSE_MAX_DEPTH = 3
BOARD_STALE_HOURS = 48
BOARD_UNMATCHED_CAP = 500
PLACED = "placed"
ONLY_CONCLUDED = "only_concluded"
UNPLACED = "unplaced"


def _board_folders(index_items: list[dict]) -> list[dict]:
    folders: list[dict] = []
    for item in _top_level_live_folders(index_items):
        path = str(item["path"])
        folders.append({"path": path, "name": str(item.get("name") or ""), "book": _root_from_path(path), "concluded": False})
    for item in _archived_matter_folders(index_items):
        path = str(item["path"])
        folders.append({"path": path, "name": str(item.get("name") or ""), "book": _root_from_path(path), "concluded": True})
    close_marker = f"Company_Data/{CLOSE_ROOT}/"
    for item in index_items:
        if item.get("type") != "folder" or item.get("deleted_at_utc"):
            continue
        path = ops_db.normalise_graph_path(str(item.get("path") or ""))
        if not path.startswith(close_marker):
            continue
        depth = len([part for part in path[len(close_marker):].split("/") if part])
        if 1 <= depth <= CLOSE_MAX_DEPTH:
            folders.append({"path": path, "name": str(item.get("name") or ""), "book": CLOSE_ROOT, "concluded": True})
    return folders


def _matter_book(path: str) -> str:
    cleaned = ops_db.normalise_graph_path(path)
    if cleaned.startswith(f"Company_Data/{CLOSE_ROOT}/"):
        return CLOSE_ROOT
    return _root_from_path(cleaned)


def assignment_board_report(
    matter_rows: list[dict],
    index_items: list[dict],
    *,
    worker_books: dict[str, str] | None = None,
    default_book: str = "Clients - NMO-CAO",
    index_refreshed_utc: str = "",
    now: datetime | None = None,
    include_concluded: bool = False,
) -> dict:
    now = now or datetime.now(timezone.utc)
    worker_books = worker_books or {}
    owner_of_book = {book: worker for worker, book in worker_books.items() if book}
    folders = _board_folders(index_items)
    by_path = {f["path"].lower(): f for f in folders}
    by_first: dict[str, list[dict]] = {}
    for folder in folders:
        tokens = _normalise_tokens(folder["name"])
        if len(tokens) >= 2:
            by_first.setdefault(tokens[0], []).append(folder)

    cases: list[dict] = []
    matched_paths: set[str] = set()
    for row in matter_rows:
        mid = str(row.get("matter_id") or "").strip()
        name = str(row.get("canonical_name") or "").strip()
        if not mid or not name:
            continue
        closed = not _is_active_matter(row)
        recorded = ops_db.normalise_graph_path(str(row.get("live_matter_folder") or ""))
        locations: list[dict] = []
        seen: set[str] = set()

        def add(folder: dict, match: str) -> None:
            if folder["path"].lower() in seen:
                return
            seen.add(folder["path"].lower())
            matched_paths.add(folder["path"].lower())
            locations.append({"book": folder["book"], "concluded": folder["concluded"], "match": match, "folder_name": folder["name"]})

        hit = by_path.get(recorded.lower()) if recorded else None
        if hit:
            add(hit, "recorded")
        tokens = _normalise_tokens(name)
        candidates = (
            [
                f for f in by_first.get(tokens[0], [])
                if _matter_folder_name_match(name, f["name"])
            ]
            if len(tokens) >= 2
            else []
        )
        by_book: dict[tuple[str, bool], list[dict]] = {}
        for folder in candidates:
            if folder["path"].lower() not in seen:
                by_book.setdefault((folder["book"], folder["concluded"]), []).append(folder)
        for book_folders in by_book.values():
            if len(book_folders) == 1:
                add(book_folders[0], "also" if hit else "name")
        live_books = sorted({loc["book"] for loc in locations if not loc["concluded"]})
        if live_books:
            placement = PLACED
        elif locations:
            placement = ONLY_CONCLUDED
        else:
            placement = UNPLACED
        if not recorded:
            recorded_state = "none"
        elif hit:
            recorded_state = "ok"
        elif locations:
            recorded_state = "moved"
        else:
            recorded_state = "missing"
        cases.append(
            {
                "matter_id": mid,
                "client_name": name,
                "closed": closed,
                "recorded_book": _matter_book(recorded),
                "recorded_state": recorded_state,
                "locations": locations,
                "placement": placement,
                "in_several_books": len(live_books) > 1,
            }
        )
    cases.sort(key=lambda c: (c["client_name"].lower(), c["matter_id"]))

    def keep(case: dict) -> bool:
        if case["closed"]:
            return include_concluded and bool(case["locations"])
        return True

    shown = [c for c in cases if keep(c)]
    concluded_total = sum(1 for c in cases if c["closed"] and c["locations"])

    books: dict[str, dict] = {}

    def book_entry(book: str) -> dict:
        return books.setdefault(
            book,
            {
                "book": book,
                "owner": owner_of_book.get(book, ""),
                "default_for_new_cases": book == default_book,
                "matter_ids": [],
                "concluded_count": 0,
                "folders_without_record": [],
            },
        )

    for book in ROOTS:
        book_entry(book)
    for case in cases:
        for loc in case["locations"]:
            entry = book_entry(loc["book"])
            if loc["concluded"] or case["closed"]:
                entry["concluded_count"] += 1
                if not include_concluded:
                    continue
            if case["matter_id"] not in entry["matter_ids"]:
                entry["matter_ids"].append(case["matter_id"])
    unmatched_total = 0
    listed_unmatched = 0
    for folder in folders:
        if folder["concluded"] or folder["path"].lower() in matched_paths:
            continue
        unmatched_total += 1
        if listed_unmatched < BOARD_UNMATCHED_CAP:
            book_entry(folder["book"])["folders_without_record"].append(folder["name"])
            listed_unmatched += 1

    live_folder_count = sum(1 for f in folders if not f["concluded"])
    refreshed = _parse_utc(index_refreshed_utc)
    stale = refreshed is None or now - refreshed > timedelta(hours=BOARD_STALE_HOURS)
    present_books = {f["book"] for f in folders if not f["concluded"]}
    indexed_book_folders = {
        ops_db.normalise_graph_path(str(i.get("path") or "")).lower()
        for i in index_items
        if i.get("type") == "folder" and not i.get("deleted_at_utc")
    }
    empty_worker_books = sorted(
        b for b in set(worker_books.values()) if b and b not in present_books and f"{LIVE_BASE}/{b}".lower() not in indexed_book_folders
    )
    reliable = live_folder_count > 0 and not stale and not empty_worker_books
    unplaced_ids = [c["matter_id"] for c in cases if not c["closed"] and c["placement"] == UNPLACED]
    return {
        "index": {
            "folder_count": len(folders),
            "refreshed_utc": index_refreshed_utc,
            "stale": stale,
            "empty": live_folder_count == 0,
            "empty_worker_books": empty_worker_books,
            "reliable": reliable,
        },
        "default_book": default_book,
        "books": sorted(books.values(), key=lambda b: (not b["matter_ids"] and not b["folders_without_record"], b["book"].lower())),
        "cases": shown,
        "unplaced": unplaced_ids,
        "totals": {
            "cases": len(shown),
            "unplaced": len(unplaced_ids),
            "concluded": concluded_total,
            "folders_without_record": unmatched_total,
            "in_several_books": sum(1 for c in shown if c["in_several_books"]),
        },
    }



GRAPH = "https://graph.microsoft.com/v1.0"


def _graph_get(url: str, access_token: Any) -> dict:
    return graph_json(url, access_token() if callable(access_token) else access_token)


def _resolve_item(path_relative_to_root: str, drive_id: str, access_token: str) -> dict:
    encoded = urllib.parse.quote(path_relative_to_root, safe="/")
    url = f"{GRAPH}/drives/{drive_id}/root:/{encoded}"
    return _graph_get(url, access_token)


def _delta_page(url: str, access_token: str) -> tuple[list, str | None, str | None]:
    data = _graph_get(url, access_token)
    items = data.get("value", [])
    return items, data.get("@odata.nextLink"), data.get("@odata.deltaLink")


def _walk_delta(start_url: str, access_token: str) -> tuple[list, str]:
    all_items: list = []
    url = start_url
    delta_link = None
    while url:
        items, next_link, dl = _delta_page(url, access_token)
        all_items.extend(items)
        url = next_link or None
        if dl:
            delta_link = dl
    return all_items, delta_link



def _logical_path(item: dict, drive_id: str) -> str:
    parent_path = item.get("parentReference", {}).get("path", "")
    prefix = f"/drives/{drive_id}/root:/"
    if parent_path.startswith(prefix):
        parent_path = parent_path[len(prefix):]
    elif parent_path == f"/drives/{drive_id}/root:":
        parent_path = ""
    parent_path = urllib.parse.unquote(parent_path)
    name = item.get("name", "")
    return f"{parent_path}/{name}" if parent_path else name



def _load_index() -> dict:
    if INDEX_PATH.exists():
        return json.loads(INDEX_PATH.read_text())
    return {"generated": None, "roots": ROOTS, "items": []}


def _index_is_fresh_enough(index: dict, *, max_age_hours: int) -> bool:
    generated = _parse_utc(str(index.get("generated") or ""))
    if generated is None:
        return False
    return datetime.now(timezone.utc) - generated <= timedelta(hours=max_age_hours)


def _save_index(index: dict) -> None:
    INDEX_PATH.parent.mkdir(exist_ok=True)
    index["generated"] = _utc_now_z()
    from atomic_json import atomic_write_json
    atomic_write_json(INDEX_PATH, index)


def _load_deltas() -> dict[str, str]:
    if not DELTA_PATH.exists():
        return {}
    try:
        data = json.loads(DELTA_PATH.read_text())
    except (OSError, ValueError) as exc:
        print(f"  delta state unreadable ({type(exc).__name__}); treating every root as new", file=sys.stderr)
        return {}
    if not isinstance(data, dict):
        return {}
    return {str(k): str(v) for k, v in data.items() if isinstance(v, str) and v}


def _save_deltas(deltas: dict[str, str]) -> None:
    DELTA_PATH.parent.mkdir(exist_ok=True)
    tmp = DELTA_PATH.with_name(f"{DELTA_PATH.name}.{os.getpid()}.tmp")
    tmp.write_text(json.dumps(deltas, indent=2, ensure_ascii=False))
    os.replace(tmp, DELTA_PATH)


def _persist_root_delta(root_name: str, delta_link: str | None) -> bool:
    if not delta_link:
        print(f"    {root_name}: Graph returned no deltaLink; keeping the stored one", file=sys.stderr)
        return False
    current = _load_deltas()
    current[root_name] = delta_link
    _save_deltas(current)
    return True


def _entry_from_graph_item(raw: dict[str, Any], drive_id: str, root_name: str) -> dict[str, Any]:
    path = _logical_path(raw, drive_id)
    return {
        "path": path,
        "name": raw.get("name", ""),
        "item_id": raw["id"],
        "drive_id": drive_id,
        "parent_item_id": raw.get("parentReference", {}).get("id", ""),
        "root_name": root_name,
        "type": "folder" if "folder" in raw else "file",
        "modified": raw.get("lastModifiedDateTime", ""),
        "size": raw.get("size"),
        "created_utc": raw.get("createdDateTime", ""),
        "created_by": _identity_name(raw.get("createdBy"), "user"),
        "created_app": _identity_name(raw.get("createdBy"), "application"),
        "modified_by": _identity_name(raw.get("lastModifiedBy"), "user"),
    }


def _identity_name(identity: Any, which: str) -> str:
    part = (identity or {}).get(which) if isinstance(identity, dict) else None
    return str((part or {}).get("displayName") or "").strip() if isinstance(part, dict) else ""


def _root_base_path(root_name: str) -> str:
    return EXTRA_ROOTS.get(root_name, LIVE_BASE)


def _by_priority(roots: list[str]) -> list[str]:
    high = [r for r in HIGH_PRIORITY_ROOTS if r in roots]
    return high + [r for r in roots if r not in high]


def _select_roots(requested_roots: list[str] | None, *, full: bool = False, tier: str = "all") -> list[str]:
    all_roots = list(ROOTS) + list(EXTRA_ROOTS)
    if not requested_roots:
        scheduled = [r for r in all_roots if r not in ON_DEMAND_ROOTS]
        if full and FULL_ROOTS:
            scheduled = [r for r in scheduled if r in FULL_ROOTS]
        if tier == "high":
            scheduled = [r for r in scheduled if r in HIGH_PRIORITY_ROOTS]
        elif tier == "normal":
            scheduled = [r for r in scheduled if r not in HIGH_PRIORITY_ROOTS]
        return _by_priority(scheduled)
    selected: list[str] = []
    invalid: list[str] = []
    for raw in requested_roots:
        for item in str(raw or "").split(","):
            root = item.strip()
            if not root:
                continue
            if root not in all_roots and DISCOVER_UNDER and "/" not in root:
                EXTRA_ROOTS[root] = DISCOVER_UNDER[0]
                all_roots.append(root)
            if root not in all_roots:
                invalid.append(root)
            elif root not in selected:
                selected.append(root)
    if invalid:
        raise SystemExit(f"Unknown graph index root(s): {', '.join(invalid)}")
    return selected


def _client_folder_paths(root_name: str) -> list[str]:
    prefix = f"{_root_base_path(root_name)}/{root_name}/"
    like = prefix.replace("\\", "\\\\").replace("%", "\\%").replace("_", "\\_") + "%"
    with ops_db.connect() as conn:
        rows = conn.execute(
            "SELECT path, item_type FROM onedrive_items WHERE deleted_at_utc IS NULL "
            "AND path LIKE ? ESCAPE '\\' COLLATE NOCASE",
            (like,),
        ).fetchall()
    out: dict[str, str] = {}
    left_behind: dict[str, str] = {}
    for path, item_type in rows:
        name, _, below = path[len(prefix):].strip("/").partition("/")
        if not name:
            continue
        if below:
            left_behind.setdefault(name.lower(), prefix + name)
        elif item_type == "folder":
            out[name.lower()] = path
    return sorted({**left_behind, **out}.values())


def select_rolling_slice(paths: list[str], percent: int, rebuilt: dict[str, str]) -> list[str]:
    if not paths:
        return []
    count = max(1, math.ceil(len(paths) * max(1, min(100, int(percent))) / 100))
    ordered = sorted(paths, key=lambda p: (rebuilt.get(ops_db.normalise_graph_path(p).lower(), ""), p))
    return ordered[:count]


def cmd_rolling(*, percent: int | None = None) -> int:
    percent = percent or ROLLING_PERCENT
    roots = [r for r in SPLIT_ROOTS if r in ROOTS]
    if not roots:
        print("No split roots configured; nothing to do.", file=sys.stderr)
        return 0
    tokens = _AccessToken()
    drive_id = shared_drive_id(tokens.get())
    stats: list[dict[str, Any]] = []
    failed: list[dict[str, str]] = []
    skipped = 0
    for root in _by_priority(roots):
        paths = _client_folder_paths(root)
        chosen = select_rolling_slice(paths, percent, _load_hot_rebuilt([{"path": p} for p in paths]))
        print(f"  Rolling {root}: {len(chosen)} of {len(paths)} client folders", file=sys.stderr)
        for path in chosen:
            if _is_hot_matter_folder_excluded(path):
                ops_db.set_meta(_hot_rebuilt_key(path), _utc_now_z())
                skipped += 1
                continue
            try:
                stats.append(_refresh_one_matter_folder(folder_path=path, drive_id=drive_id, access_token=tokens.get))
            except Exception as exc:
                failed.append({"path": path, "error": f"{type(exc).__name__}: {str(exc)[:120]}"})
                print(f"    FAILED {path}: {exc}", file=sys.stderr)
    summary = {"mode": "rolling", "percent": percent, "folders": len(stats), "skipped": skipped, "failed": failed}
    _record_refresh_event("failed" if failed and not stats else "success", summary)
    return 1 if failed and not stats else 0


HOT_REBUILT_META_PREFIX = "graph_index.hot_rebuilt:"


def _hot_rebuilt_key(path: str) -> str:
    return HOT_REBUILT_META_PREFIX + ops_db.normalise_graph_path(path).lower()


def _already_rebuilt_since(candidate: dict[str, Any], rebuilt: dict[str, str]) -> bool:
    stamp = _parse_utc(str(rebuilt.get(ops_db.normalise_graph_path(candidate["path"]).lower()) or ""))
    return stamp is not None and candidate["latest_modified"] <= stamp


def _load_hot_rebuilt(candidates: list[dict[str, Any]]) -> dict[str, str]:
    out: dict[str, str] = {}
    for item in candidates:
        key = ops_db.normalise_graph_path(item["path"]).lower()
        value = ops_db.get_meta(_hot_rebuilt_key(item["path"]), "")
        if value:
            out[key] = str(value)
    return out


def select_hot_matter_folders(
    items: list[dict[str, Any]],
    *,
    hours: int = DEFAULT_HOT_HOURS,
    min_changes: int = DEFAULT_HOT_MIN_CHANGES,
    limit: int = DEFAULT_HOT_LIMIT,
    rebuilt: dict[str, str] | None = None,
) -> list[dict[str, Any]]:
    cutoff = datetime.now(timezone.utc) - timedelta(hours=max(1, int(hours or DEFAULT_HOT_HOURS)))
    threshold = max(1, int(min_changes or DEFAULT_HOT_MIN_CHANGES))
    max_rows = max(1, int(limit or DEFAULT_HOT_LIMIT))
    candidates: dict[str, dict[str, Any]] = {}
    for item in items:
        if item.get("deleted_at_utc"):
            continue
        path = ops_db.normalise_graph_path(str(item.get("path") or ""))
        matter_folder = _matter_folder_from_path(path)
        if not matter_folder:
            continue
        if _is_hot_matter_folder_excluded(matter_folder):
            continue
        modified = _parse_utc(str(item.get("modified") or item.get("modified_utc") or ""))
        if modified is None or modified < cutoff:
            continue
        entry = candidates.setdefault(
            matter_folder,
            {
                "path": matter_folder,
                "root_name": _root_from_path(matter_folder),
                "changes": 0,
                "latest_modified": modified,
            },
        )
        entry["changes"] += 1
        if modified > entry["latest_modified"]:
            entry["latest_modified"] = modified
    hot = [item for item in candidates.values() if int(item["changes"]) >= threshold]
    if rebuilt:
        hot = [item for item in hot if not _already_rebuilt_since(item, rebuilt)]
    hot.sort(key=lambda item: (int(item["changes"]), item["latest_modified"]), reverse=True)
    return [
        {
            "path": item["path"],
            "root_name": item["root_name"],
            "changes": item["changes"],
            "latest_modified": item["latest_modified"].isoformat().replace("+00:00", "Z"),
        }
        for item in hot[:max_rows]
    ]


POST_REFRESH_WATCHERS = (
    "folder_delta", "folder_renames", "folder_layout", "folder_hygiene", "intro_changes", "case_moves",
    "jordan_folder_watch",
)


def _watcher_log_line(summary: dict[str, Any]) -> str:
    parts: list[str] = []
    for name in POST_REFRESH_WATCHERS:
        if f"{name}_error" in summary:
            parts.append(f"{name} FAILED ({summary[f'{name}_error']})")
            continue
        if name not in summary:
            parts.append(f"{name} did not run")
            continue
        result = summary[name]
        if isinstance(result, dict):
            numbers = [f"{k}={int(v)}" for k, v in result.items() if isinstance(v, (int, float, bool))]
            reason = result.get("skipped")
            if isinstance(reason, str) and reason:
                numbers.append("skipped: " + reason[:60])
            parts.append(f"{name} " + (", ".join(numbers) or "ok"))
        elif isinstance(result, (int, float, bool)):
            parts.append(f"{name} {int(result)}")
        elif isinstance(result, (list, tuple, set)):
            parts.append(f"{name} {len(result)}")
        else:
            parts.append(f"{name} ok")
    return "Post-refresh checks: " + "; ".join(parts)


def _watchers_skipped_line(hot_matter_folders: bool, summary: dict[str, Any]) -> str:
    if hot_matter_folders:
        return "Post-refresh checks skipped: hot mode."
    if summary.get("failed_roots"):
        return f"Post-refresh checks skipped: {len(summary['failed_roots'])} root(s) did not refresh."
    return "Post-refresh checks skipped."


def _record_refresh_event(status: str, summary: dict[str, Any]) -> None:
    try:
        from telemetry_sqlite import record_runtime_event

        record_runtime_event(
            {
                "timestamp": _utc_now_z(),
                "event_name": "graph_index_refresh",
                "runtime_label": os.getenv("CASEFORGE_RUNTIME_LABEL", "graph-index"),
                "model_label": os.getenv("CASEFORGE_MODEL_LABEL", ""),
                "command": "python3 tools/graph_index.py refresh",
                "files_read": ["ops/caseforge-ops.sqlite3", "artifacts/onedrive-index-delta.json"],
                "files_written": ["ops/caseforge-ops.sqlite3", "artifacts/onedrive-index.json", "artifacts/onedrive-index-delta.json"],
                "sections_skipped": [] if status == "success" else ["graph_index_refresh"],
                "metrics": {"status": status, **summary},
            }
        )
    except Exception:
        pass



class _AccessToken:

    MAX_AGE_SECONDS = 40 * 60

    def __init__(self, fetch: Any = None, clock: Any = None) -> None:
        self._fetch = fetch or token
        self._clock = clock or time.monotonic
        self._value = ""
        self._fetched_at = 0.0

    def get(self) -> str:
        now = self._clock()
        if not self._value or now - self._fetched_at >= self.MAX_AGE_SECONDS:
            if self._value:
                _reset_token_cache()
            self._value = self._fetch()
            self._fetched_at = now
        return self._value


def _refresh_one_root(
    *,
    root_name: str,
    full: bool,
    drive_id: str,
    access_token: Any,
    deltas: dict[str, str],
    item_map: dict[str, dict[str, Any]],
    base_path: str = LIVE_BASE,
) -> dict[str, Any]:
    root_path = f"{base_path}/{root_name}"
    print(f"  Indexing {root_name} ...", file=sys.stderr)

    if deltas.get(root_name) and not full:
        start_url = deltas[root_name]
        print("    (delta)", file=sys.stderr)
    else:
        item = _resolve_item(root_path, drive_id, access_token)
        item_id = item["id"]
        start_url = (
            f"https://graph.microsoft.com/v1.0/drives/{drive_id}"
            f"/items/{item_id}/delta"
        )

    try:
        raw_items, delta_link = _walk_delta(start_url, access_token)
    except urllib.error.HTTPError as exc:
        if exc.code != 410 or full:
            raise
        print("    delta token expired; running full refresh for this root", file=sys.stderr)
        item_map = {k: v for k, v in item_map.items() if v.get("root_name") != root_name}
        item = _resolve_item(root_path, drive_id, access_token)
        item_id = item["id"]
        start_url = (
            f"https://graph.microsoft.com/v1.0/drives/{drive_id}"
            f"/items/{item_id}/delta"
        )
        raw_items, delta_link = _walk_delta(start_url, access_token)
        full = True
    if full:
        ops_db.reset_root_for_full_refresh(root_name, drive_id)

    added = deleted = 0
    root_entries: list[dict[str, Any]] = []
    for raw in raw_items:
        if raw.get("root"):
            continue
        if raw.get("deleted"):
            item_map = {k: v for k, v in item_map.items() if v.get("item_id") != raw["id"]}
            ops_db.mark_onedrive_deleted(drive_id=drive_id, item_id=str(raw["id"]))
            deleted += 1
            continue

        entry = _entry_from_graph_item(raw, drive_id, root_name)
        item_map[entry["path"]] = entry
        root_entries.append(entry)
        added += 1

    if root_entries:
        ops_db.upsert_onedrive_items(root_entries, root_name=root_name, default_drive_id=drive_id)

    if _persist_root_delta(root_name, delta_link):
        deltas[root_name] = delta_link

    print(f"    {added} items processed, {deleted} deleted", file=sys.stderr)
    return {"root": root_name, "mode": "full" if full else "delta", "processed": added, "deleted": deleted}


def _indexed_folder_id(folder_path: str, drive_id: str) -> str:
    cleaned = ops_db.normalise_graph_path(folder_path)
    with ops_db.connect() as conn:
        rows = conn.execute(
            "SELECT path, item_id, parent_item_id FROM onedrive_items WHERE drive_id = ? AND deleted_at_utc IS NULL "
            "AND (path = ? COLLATE NOCASE OR (path >= ? COLLATE NOCASE AND path < ? COLLATE NOCASE)) ORDER BY path",
            (drive_id, cleaned, f"{cleaned}/", f"{cleaned}0"),
        ).fetchall()
    parent = ""
    for path, item_id, parent_id in rows:
        if len(path) == len(cleaned):
            return str(item_id)
        if not parent and "/" not in path[len(cleaned) + 1:]:
            parent = str(parent_id or "")
    return parent


def _find_moved_folder(folder_path: str, drive_id: str, access_token: Any) -> dict | None:
    item_id = _indexed_folder_id(folder_path, drive_id)
    if not item_id:
        return None
    try:
        item = _graph_get(f"{GRAPH}/drives/{drive_id}/items/{urllib.parse.quote(item_id, safe='')}", access_token)
    except urllib.error.HTTPError as exc:
        if exc.code != 404:
            raise
        return None
    new_path = _logical_path(item, drive_id)
    return item if "folder" in item and _matter_folder_from_path(new_path) else None


def _refresh_one_matter_folder(*, folder_path: str, drive_id: str, access_token: str) -> dict[str, Any]:
    root_name = _root_from_path(folder_path)
    if root_name not in ROOTS:
        raise RuntimeError(f"Path is not under a configured live root: {folder_path}")
    if _is_hot_matter_folder_excluded(folder_path):
        raise RuntimeError(f"Hot refresh is excluded for archive/concluded folder: {folder_path}")
    print(f"  Rebuilding hot matter folder {folder_path} ...", file=sys.stderr)
    started = _utc_now_z()
    moved_from = ""
    try:
        item = _resolve_item(folder_path, drive_id, access_token)
    except urllib.error.HTTPError as exc:
        if exc.code != 404:
            raise
        found = _find_moved_folder(folder_path, drive_id, access_token)
        if found is None:
            ops_db.reset_path_for_full_refresh(folder_path, drive_id)
            print("    not found (HTTP 404); its index rows are marked deleted", file=sys.stderr)
            return {"path": folder_path, "root": root_name, "processed": 0, "deleted": 0, "gone": True}
        item, moved_from = found, folder_path
        folder_path = _logical_path(item, drive_id)
        root_name = _root_from_path(folder_path)
        print(f"    moved; rebuilding it at {folder_path}", file=sys.stderr)
    item_id = item["id"]
    root_entry = _entry_from_graph_item(item, drive_id, root_name)
    start_url = (
        f"https://graph.microsoft.com/v1.0/drives/{drive_id}"
        f"/items/{item_id}/delta"
    )
    raw_items, _delta_link = _walk_delta(start_url, access_token)

    entries = [root_entry]
    deleted_ids: list[str] = []
    for raw in raw_items:
        if raw.get("root"):
            continue
        if raw.get("deleted"):
            deleted_ids.append(str(raw["id"]))
            continue
        entries.append(_entry_from_graph_item(raw, drive_id, root_name))

    written = ops_db.replace_onedrive_subtree(
        folder_path, drive_id, entries, deleted_item_ids=deleted_ids, root_name=root_name
    )
    if moved_from:
        ops_db.reset_path_for_full_refresh(moved_from, drive_id)
    ops_db.set_meta(_hot_rebuilt_key(folder_path), started)
    deleted = len(deleted_ids)
    print(f"    {written} items rebuilt, {deleted} deleted", file=sys.stderr)
    stats = {"path": folder_path, "root": root_name, "processed": written, "deleted": deleted}
    return {**stats, "moved_from": moved_from} if moved_from else stats


def _refresh_roots(
    selected_roots: list[str], refresh_one: Any
) -> tuple[list[dict[str, Any]], list[dict[str, str]]]:
    stats: list[dict[str, Any]] = []
    failed: list[dict[str, str]] = []
    for root_name in selected_roots:
        try:
            stats.append(refresh_one(root_name))
        except urllib.error.HTTPError as exc:
            if exc.code != 404:
                raise
            print(f"  {root_name}: root not found (HTTP 404), skipped", file=sys.stderr)
            failed.append({"root": root_name, "error": "not found (HTTP 404)"})
    return stats, failed


def _write_json_mirror(*, full: bool, hot_matter_folders: bool) -> bool:
    if not full or hot_matter_folders:
        return False
    _save_index({"roots": list(ROOTS) + list(EXTRA_ROOTS), "items": ops_db.list_onedrive_items()})
    return True


def cmd_refresh(
    *,
    full: bool,
    reconcile_sql: bool,
    roots: list[str] | None = None,
    hot_matter_folders: bool = False,
    hot_hours: int = DEFAULT_HOT_HOURS,
    hot_min_changes: int = DEFAULT_HOT_MIN_CHANGES,
    hot_limit: int = DEFAULT_HOT_LIMIT,
    tier: str = "all",
) -> int:
    selected_roots = _select_roots(roots, full=full, tier=tier)
    if hot_matter_folders:
        if roots:
            raise SystemExit("--hot-matter-folders cannot be combined with --root")
        cutoff = datetime.now(timezone.utc) - timedelta(hours=max(1, int(hot_hours or DEFAULT_HOT_HOURS)))
        recent = ops_db.list_onedrive_modified_since(cutoff.strftime("%Y-%m-%dT%H:%M:%SZ"), prefix=LIVE_BASE)
        hot_all = select_hot_matter_folders(
            recent, hours=hot_hours, min_changes=hot_min_changes, limit=max(len(recent), 1)
        )
        hot = select_hot_matter_folders(
            recent,
            hours=hot_hours,
            min_changes=hot_min_changes,
            limit=hot_limit,
            rebuilt=_load_hot_rebuilt(hot_all),
        )
        if not hot:
            summary = {
                "mode": "hot-matter-folders",
                "hot_hours": hot_hours,
                "hot_min_changes": hot_min_changes,
                "hot_limit": hot_limit,
                "folders_selected": 0,
            }
            print("No hot matter folders selected; index unchanged.", file=sys.stderr)
            _record_refresh_event("success", summary)
            return 0

    tokens = _AccessToken()
    access_token = tokens.get()
    drive_id = shared_drive_id(access_token)

    scoped = bool(roots) or len(selected_roots) < len(ROOTS) + len(EXTRA_ROOTS)
    deltas = {} if full and not scoped else _load_deltas()

    item_map: dict[str, dict] = {}
    refresh_summary: dict[str, Any]
    if hot_matter_folders:
        folder_stats = [_refresh_one_matter_folder(folder_path=item["path"], drive_id=drive_id, access_token=tokens.get()) for item in hot]
        refresh_summary = {
            "mode": "hot-matter-folders",
            "hot_hours": hot_hours,
            "hot_min_changes": hot_min_changes,
            "hot_limit": hot_limit,
            "folders_selected": len(hot),
            "folders": folder_stats,
        }
    else:
        root_stats, failed_roots = _refresh_roots(
            selected_roots,
            lambda root_name: _refresh_one_root(
                root_name=root_name,
                full=full,
                drive_id=drive_id,
                access_token=tokens.get,
                deltas=deltas,
                item_map=item_map,
                base_path=_root_base_path(root_name),
            ),
        )
        refresh_summary = {
            "mode": "full" if full else "delta",
            "roots": root_stats,
            "selected_roots": selected_roots,
            "failed_roots": failed_roots,
        }

    total = ops_db.count_onedrive_items()
    refresh_summary["total_items"] = total
    if _write_json_mirror(full=full, hot_matter_folders=hot_matter_folders):
        refresh_summary["json_mirror_written"] = True
        print(f"Index saved: {total} items → {ops_db.resolve_ops_db_path()} and {INDEX_PATH}", file=sys.stderr)
    else:
        print(f"Index saved: {total} items → {ops_db.resolve_ops_db_path()}", file=sys.stderr)
    if reconcile_sql:
        try:
            summary = reconcile_sql_live_matter_folders(ops_db.list_onedrive_folders())
            refresh_summary["sql_reconcile"] = summary
            print(
                "SQL live folder reconcile: "
                f"{summary['updates_applied']} updated "
                f"from {summary['matters_scanned']} matters",
                file=sys.stderr,
            )
        except Exception as exc:
            _record_reconcile_event("failed", {"error": str(exc)})
            refresh_summary["sql_reconcile_error"] = str(exc)
            print(f"SQL live folder reconcile failed: {exc}", file=sys.stderr)
        try:
            import clientdb_sql

            new_rows = clientdb_sql.seed_matter_folder_locations_from_matters()
            refresh_summary["mirror_reseed_new_rows"] = new_rows
            print(
                f"Matter folder mirror reseed: ran for all matters with a live_matter_folder "
                f"({new_rows} new mirror rows; existing rows refreshed in place)",
                file=sys.stderr,
            )
        except Exception as exc:
            refresh_summary["mirror_reseed_error"] = str(exc)
            print(f"Matter folder mirror reseed failed: {exc}", file=sys.stderr)
    if not hot_matter_folders and not refresh_summary.get("failed_roots"):
        try:
            from agwu import folder_delta

            refresh_summary["folder_delta"] = folder_delta.run(
                live_base=LIVE_BASE,
                roots=list(ROOTS),
                excluded=HOT_REFRESH_EXCLUDED_FOLDER_PATTERNS,
            )
        except Exception as exc:
            refresh_summary["folder_delta_error"] = f"{type(exc).__name__}"
            print(f"Folder delta check failed: {type(exc).__name__}", file=sys.stderr)
        try:
            from agwu import folder_rename_watch

            refresh_summary["folder_renames"] = folder_rename_watch.run()
        except Exception as exc:
            refresh_summary["folder_renames_error"] = f"{type(exc).__name__}"
            print(f"Folder rename watch failed: {type(exc).__name__}", file=sys.stderr)
        try:
            from onboarding.pipeline import finished_papers

            refresh_summary["finished_papers"] = finished_papers.scan_renamed()
        except Exception as exc:
            refresh_summary["finished_papers_error"] = f"{type(exc).__name__}"
            print(f"Finished papers scan failed: {type(exc).__name__}", file=sys.stderr)
        try:
            from agwu import folder_layout_check

            refresh_summary["folder_layout"] = folder_layout_check.run()
        except Exception as exc:
            refresh_summary["folder_layout_error"] = f"{type(exc).__name__}"
            print(f"Folder layout check failed: {type(exc).__name__}", file=sys.stderr)
        try:
            from agwu import folder_hygiene_watch

            refresh_summary["folder_hygiene"] = folder_hygiene_watch.run()
        except Exception as exc:
            refresh_summary["folder_hygiene_error"] = f"{type(exc).__name__}"
            print(f"Folder hygiene watch failed: {type(exc).__name__}", file=sys.stderr)
        try:
            from agwu import intro_change_watch

            refresh_summary["intro_changes"] = intro_change_watch.run()
        except Exception as exc:
            refresh_summary["intro_changes_error"] = f"{type(exc).__name__}"
            print(f"Intro change watch failed: {type(exc).__name__}", file=sys.stderr)
        try:
            from vergil import moved_from_sync

            refresh_summary["case_moves"] = moved_from_sync.announce_moves()
        except Exception as exc:
            refresh_summary["case_moves_error"] = f"{type(exc).__name__}"
            print(f"Case move announcement failed: {type(exc).__name__}", file=sys.stderr)
        try:
            from agwu import jordan_folder_watch

            refresh_summary["jordan_folder_watch"] = jordan_folder_watch.run(
                live_base=LIVE_BASE, excluded=HOT_REFRESH_EXCLUDED_FOLDER_PATTERNS
            )
        except Exception as exc:
            refresh_summary["jordan_folder_watch_error"] = f"{type(exc).__name__}"
            print(f"Jordan folder watch failed: {type(exc).__name__}", file=sys.stderr)
        print(_watcher_log_line(refresh_summary))
    else:
        print(_watchers_skipped_line(hot_matter_folders, refresh_summary))
    if refresh_summary.get("failed_roots"):
        names = ", ".join(row["root"] for row in refresh_summary["failed_roots"])
        print(f"Index refresh incomplete: root(s) not refreshed: {names}", file=sys.stderr)
        _record_refresh_event("partial", refresh_summary)
        return 1
    _record_refresh_event("success", refresh_summary)
    return 0



def cmd_lookup(name: str, folders_only: bool, limit: int) -> int:
    results = ops_db.search_onedrive_items(name, folders_only=folders_only, limit=limit)
    if not results and INDEX_PATH.exists() and ops_db.count_onedrive_items() == 0:
        index = _load_index()
        max_age_hours = _json_fallback_max_age_hours()
        if _index_is_fresh_enough(index, max_age_hours=max_age_hours):
            ops_db.import_onedrive_index_json(INDEX_PATH)
            results = ops_db.search_onedrive_items(name, folders_only=folders_only, limit=limit)
        else:
            print(
                f"Ignoring stale JSON fallback {INDEX_PATH} "
                f"(older than {max_age_hours} hours). Run: python tools/graph_index.py refresh --full",
                file=sys.stderr,
            )
    print(json.dumps(results, indent=2, ensure_ascii=False))
    if not results:
        print(f"No matches for '{name}'. Run: python tools/graph_index.py refresh", file=sys.stderr)
        return 1
    return 0



def main() -> int:
    parser = argparse.ArgumentParser(description="CaseForge OneDrive index tool")
    sub = parser.add_subparsers(dest="cmd", required=True)

    p_refresh = sub.add_parser("refresh", help="Update index (delta by default)")
    p_refresh.add_argument("--full", action="store_true", help="Full re-index, ignore delta tokens")
    p_refresh.add_argument("--root", action="append", default=[], help="Restrict refresh to a configured root; repeatable or comma-separated.")
    p_refresh.add_argument("--hot-matter-folders", action="store_true", help="Full-refresh recently active top-level matter folders only.")
    p_refresh.add_argument("--hot-hours", type=int, default=DEFAULT_HOT_HOURS, help="Lookback window for --hot-matter-folders.")
    p_refresh.add_argument("--hot-min-changes", type=int, default=DEFAULT_HOT_MIN_CHANGES, help="Minimum recently modified indexed descendants for a hot matter folder.")
    p_refresh.add_argument("--hot-limit", type=int, default=DEFAULT_HOT_LIMIT, help="Maximum hot matter folders to rebuild in one run.")
    p_refresh.add_argument("--tier", choices=("all", "high", "normal"), default="all", help="Only the high-priority roots, or only the rest (scheduled runs).")
    p_refresh.add_argument("--rolling", action="store_true", help="Rebuild a slice of each split root, one client folder at a time, oldest first.")
    p_refresh.add_argument("--rolling-percent", type=int, default=0, help="Share of client folders per rolling run (default: the profile's).")
    p_refresh.add_argument(
        "--no-sql-reconcile",
        action="store_true",
        help="Skip post-refresh SQL live_matter_folder reconciliation.",
    )

    p_lookup = sub.add_parser("lookup", help="Search index by name")
    p_lookup.add_argument("name", help="Name or path substring to search")
    p_lookup.add_argument("--folders", action="store_true", help="Folders only")
    p_lookup.add_argument("--limit", type=int, default=20, help="Max results (default 20)")

    sub.add_parser("roots", help="List configured index roots")
    sub.add_parser("stale-folders", help="List matters whose recorded folder is missing from the index (ids only)")

    args = parser.parse_args()

    if args.cmd == "refresh" and args.rolling:
        return cmd_rolling(percent=args.rolling_percent or None)
    if args.cmd == "refresh":
        return cmd_refresh(
            full=args.full,
            reconcile_sql=not args.no_sql_reconcile,
            roots=args.root,
            hot_matter_folders=args.hot_matter_folders,
            hot_hours=args.hot_hours,
            hot_min_changes=args.hot_min_changes,
            hot_limit=args.hot_limit,
            tier=args.tier,
        )
    if args.cmd == "lookup":
        return cmd_lookup(args.name, folders_only=args.folders, limit=args.limit)
    if args.cmd == "stale-folders":
        return cmd_stale_folders()
    if args.cmd == "roots":
        for r in ROOTS:
            print(f"  {LIVE_BASE}/{r}")
        for r, base in EXTRA_ROOTS.items():
            print(f"  {base}/{r}  (extra, no matter reconciliation)")
        return 0
    return 1


if __name__ == "__main__":
    raise SystemExit(main())
