#!/usr/bin/env python3
"Folder hygiene watch: the client's statement belongs in Client's Docs, and only it."
from __future__ import annotations

import argparse
import hashlib
import sys
import tempfile
from pathlib import Path
from typing import Any

TOOLS_DIR = Path(__file__).resolve().parent.parent
if str(TOOLS_DIR) not in sys.path:
    sys.path.insert(0, str(TOOLS_DIR))

import ops_db
import robot_notices
from agwu.folder_layout_check import _live_case_folders

KIND = "folder_hygiene"
OPS_CHANGE_LOG_EXCLUDED = {"folder_hygiene_seen": "the baseline of files already flagged: a record kept by this check itself, not client data a person edits"}
MIN_FOLDERS_TO_TRUST = 30
MAX_INDIVIDUAL = 8

RULE_TITLES = {
    "clients_docs_not_statement": "Client's Docs holds a file that is not the client's statement",
    "own_statement_stray": "A statement of ours is in Other Side's Docs or Court Orders",
}
RULE_ADVICE = {
    "clients_docs_not_statement": "Client's Docs holds the client's statement only. File it in its own folder (counsel, court, police, evidence...).",
    "own_statement_stray": "Nothing in the file says the court sealed it, so it looks like our own copy. If it is ours, move it to Client's Docs.",
}


def ensure_tables(conn) -> None:
    conn.execute(
        "CREATE TABLE IF NOT EXISTS folder_hygiene_seen (item_id TEXT NOT NULL, drive_id TEXT NOT NULL, rule TEXT NOT NULL, "
        "matter_id TEXT NOT NULL DEFAULT '', name TEXT NOT NULL, first_seen_utc TEXT NOT NULL, PRIMARY KEY (drive_id, item_id, rule))"
    )


def current_findings(conn) -> list[dict[str, str]]:
    "Every file now breaking Rule 3 or 4 in a live linked case folder (names only; Rule 4 not yet PDF-checked)."
    import graph_files
    from monitoring import folder_lint

    found: list[dict[str, str]] = []
    for matter_id, drive_id, case_id, _path in _live_case_folders(conn):
        subs = conn.execute(
            "SELECT item_id, name, path FROM onedrive_items WHERE drive_id = ? AND parent_item_id = ? AND item_type = 'folder' "
            "AND deleted_at_utc IS NULL", (drive_id, case_id),
        ).fetchall()
        for sub_id, sub_name, sub_path in subs:
            if graph_files.folder_kind(str(sub_name)).kind not in {"clients_docs", "other_sides_docs", "court_orders"}:
                continue
            files = conn.execute(
                "SELECT item_id, name, path FROM onedrive_items WHERE drive_id = ? AND parent_item_id = ? AND item_type = 'file' "
                "AND deleted_at_utc IS NULL", (drive_id, str(sub_id)),
            ).fetchall()
            by_id = {str(n): (str(i), str(p)) for i, n, p in files}
            items = [{"name": n, "file": {"indexed": True}} for n in by_id]
            for finding in folder_lint.lint_clients_docs(str(sub_path), items) + folder_lint.lint_statement_strays(str(sub_path), items):
                item_id, path = by_id[finding["name"]]
                found.append({"matter_id": matter_id, "drive_id": drive_id, "item_id": item_id, "rule": finding["rule"], "name": finding["name"], "path": path})
    return found


def sealed_by_text(path: str) -> bool | None:
    "True when a PDF carries wording that shows the court sealed or issued it, False when it does not, None when it"
    from onboarding.pipeline import court_copies

    if not path.lower().endswith(".pdf"):
        return None
    try:
        import graph_files
        from onboarding.pipeline import client_letters

        with tempfile.TemporaryDirectory() as tmp:
            out = Path(tmp) / "f.pdf"
            graph_files.download(path, out)
            text = client_letters.pdf_text(out.read_bytes())
    except Exception:
        return None
    if not text.strip():
        return None
    return bool(court_copies._ISSUE_TEXT_RE.search(text))


def run(*, db_path: str | Path | None = None, check_pdf=sealed_by_text) -> dict[str, Any]:
    summary: dict[str, Any] = {"flagged": 0, "new": 0, "raised": 0, "sealed_skipped": 0}
    notices: list[dict[str, str]] = []
    now = ops_db.utc_now_z()
    with ops_db.connect(db_path) as conn:
        ensure_tables(conn)
        if conn.execute("SELECT COUNT(*) FROM onedrive_items WHERE item_type = 'folder' AND deleted_at_utc IS NULL").fetchone()[0] < MIN_FOLDERS_TO_TRUST:
            return {**summary, "skipped": "the folder index looks partial"}
        first_run = conn.execute("SELECT COUNT(*) FROM folder_hygiene_seen").fetchone()[0] == 0
        if first_run:
            conn.execute(
                "INSERT OR IGNORE INTO folder_hygiene_seen (item_id, drive_id, rule, name, first_seen_utc) VALUES ('', '', '_baseline', '', ?)", (now,)
            )
        known = {(r[0], r[1], r[2]) for r in conn.execute("SELECT drive_id, item_id, rule FROM folder_hygiene_seen").fetchall()}
        now_keys = set()
        for f in current_findings(conn):
            key = (f["drive_id"], f["item_id"], f["rule"])
            now_keys.add(key)
            summary["flagged"] += 1
            if key in known:
                continue
            conn.execute(
                "INSERT OR IGNORE INTO folder_hygiene_seen (item_id, drive_id, rule, matter_id, name, first_seen_utc) VALUES (?, ?, ?, ?, ?, ?)",
                (f["item_id"], f["drive_id"], f["rule"], f["matter_id"], f["name"], now),
            )
            if first_run:
                continue
            if f["rule"] == "own_statement_stray" and check_pdf(f["path"]) is True:
                summary["sealed_skipped"] += 1
                continue
            summary["new"] += 1
            notices.append(f)
        conn.commit()
    for key in known - now_keys:
        if key[2] == "_baseline":
            continue
        robot_notices.resolve(f"folder_hygiene:{key[1]}:{key[2]}", db_path=db_path)
    if len(notices) > MAX_INDIVIDUAL:
        robot_notices.add(
            KIND, f"{len(notices)} files are in a folder they do not belong in",
            "Client's Docs holds a file that is not a statement, or a statement of ours is in Other Side's Docs or Court Orders "
            "(a handover or re-index?). Run: python3 tools/agwu/folder_hygiene_watch.py run",
            dedupe_key=f"folder_hygiene_many:{now[:10]}", db_path=db_path,
        )
        summary["raised"] = 1
        return summary
    for f in notices:
        robot_notices.add(
            KIND, RULE_TITLES[f["rule"]], f"{f['name']}. {RULE_ADVICE[f['rule']]}",
            matter_id=f["matter_id"], dedupe_key=f"folder_hygiene:{f['item_id']}:{f['rule']}", db_path=db_path,
        )
        summary["raised"] += 1
    return summary


def scan(*, db_path: str | Path | None = None, check_pdf=sealed_by_text) -> dict[str, Any]:
    "One-off: the PDF check over every current Rule 4 hit. Counts and hashed matters only; nothing is written."
    counts = {"sealed (court's copy)": 0, "no sealing wording (ours?)": 0, "unreadable or not a PDF": 0}
    matters: dict[str, set[str]] = {k: set() for k in counts}
    with ops_db.connect(db_path) as conn:
        hits = [f for f in current_findings(conn) if f["rule"] == "own_statement_stray"]
    for f in hits:
        verdict = check_pdf(f["path"])
        label = "unreadable or not a PDF" if verdict is None else "sealed (court's copy)" if verdict else "no sealing wording (ours?)"
        counts[label] += 1
        matters[label].add(hashlib.sha1(f["matter_id"].encode()).hexdigest()[:8])
    return {"checked": len(hits), "counts": counts, "matters": {k: len(v) for k, v in matters.items()}}


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("command", choices=["run", "scan"])
    args = parser.parse_args(argv)
    print(run() if args.command == "run" else scan())
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
