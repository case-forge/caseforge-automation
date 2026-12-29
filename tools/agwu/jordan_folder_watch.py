#!/usr/bin/env python3
"Telegram alert when a client folder enters or leaves the Jordan book."
from __future__ import annotations

import argparse
import sys
from pathlib import Path
from typing import Any, Iterable

TOOLS_DIR = Path(__file__).resolve().parent.parent
if str(TOOLS_DIR) not in sys.path:
    sys.path.insert(0, str(TOOLS_DIR))

import ops_db
from agwu import folder_delta
from monitoring import telegram_secretary_alert

BOOK = "Clients - Jordan"
BASELINE_KIND = "jordan_baseline"
MAX_INDIVIDUAL = 8

OPS_CHANGE_LOG_EXCLUDED = {"jordan_folder_members": "folder watcher's last-seen set (a dedupe table)"}


def ensure_tables(conn) -> None:
    folder_delta.ensure_state_table(conn)
    conn.execute(
        "CREATE TABLE IF NOT EXISTS jordan_folder_members ("
        "item_id TEXT PRIMARY KEY, first_seen_utc TEXT NOT NULL)"
    )


def _matter_id(conn, item_id: str) -> str:
    row = conn.execute(
        "SELECT matter_id FROM matter_onedrive_roots WHERE folder_item_id = ? LIMIT 1", (item_id,)
    ).fetchone()
    return str(row[0]) if row else ""


def _where_now(conn, item_id: str) -> str:
    "The book a departed folder now sits in, or '' when the index no longer has it."
    row = conn.execute(
        "SELECT path FROM onedrive_items WHERE item_id = ? AND item_type = 'folder' "
        "AND deleted_at_utc IS NULL LIMIT 1",
        (item_id,),
    ).fetchone()
    return folder_delta._book_of(row[0]) if row else ""


def _line(kind: str, matter_id: str, book: str = "") -> str:
    who = f"matter {matter_id}" if matter_id else "a folder with no client record"
    if kind == "in":
        return f"Put into the Jordan folder: {who}."
    return f"Taken out of the Jordan folder: {who}, now in {book}." if book else f"Taken out of the Jordan folder: {who}, no longer in the index."


def build_messages(conn, arrived: list[dict[str, str]], departed: list[str]) -> list[str]:
    if len(arrived) + len(departed) > MAX_INDIVIDUAL:
        return [f"Jordan folder: {len(arrived)} put in, {len(departed)} taken out in one refresh. Looks like a re-index or handover; check the client viewer."]
    lines = [_line("in", _matter_id(conn, f["item_id"])) for f in arrived]
    lines += [_line("out", _matter_id(conn, i), _where_now(conn, i)) for i in departed]
    return lines


def run(*, live_base: str, excluded: Iterable[Any] = (), db_path: str | Path | None = None, send=None) -> dict[str, Any]:
    "One pass. Never raises for a data problem: returns what it did (or why it did nothing)."
    if send is None:
        send = telegram_secretary_alert.send_secretary_alert
    with ops_db.connect(db_path) as conn:
        ensure_tables(conn)
        folders = folder_delta.client_folders(conn, live_base=live_base, roots=[BOOK], excluded=excluded)
        if not folders:
            return {"skipped": "no Jordan client folders indexed; index looks partial"}
        now_ids = {f["item_id"] for f in folders}
        before = {r[0] for r in conn.execute("SELECT item_id FROM jordan_folder_members").fetchall()}
        first_run = not conn.execute("SELECT 1 FROM folder_delta_seen WHERE kind = ?", (BASELINE_KIND,)).fetchone()
        arrived = [f for f in folders if f["item_id"] not in before]
        departed = sorted(before - now_ids)
        if not first_run and (arrived or departed):
            for text in build_messages(conn, arrived, departed):
                outcome = send(text) or {}
                if not outcome.get("sent"):
                    return {"arrived": len(arrived), "departed": len(departed), "alerted": False, "reason": outcome.get("reason", "send_failed")}
        stamp = ops_db.utc_now_z()
        conn.executemany(
            "INSERT OR IGNORE INTO jordan_folder_members (item_id, first_seen_utc) VALUES (?, ?)",
            [(f["item_id"], stamp) for f in arrived],
        )
        conn.executemany("DELETE FROM jordan_folder_members WHERE item_id = ?", [(i,) for i in departed])
        folder_delta._mark(conn, BASELINE_KIND, ["done"])
        conn.commit()
    return {"arrived": len(arrived), "departed": len(departed), "alerted": not first_run and bool(arrived or departed), "first_run": first_run}


def main(argv: list[str] | None = None) -> int:
    argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter).add_argument("command", choices=["run"])
    import graph_index

    print(run(live_base=graph_index.LIVE_BASE, excluded=graph_index.HOT_REFRESH_EXCLUDED_FOLDER_PATTERNS))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
