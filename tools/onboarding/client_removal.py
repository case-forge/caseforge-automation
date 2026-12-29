#!/usr/bin/env python3
"Remove a client (soft, 30-day Undo)."
from __future__ import annotations

import argparse
import contextlib
import datetime as dt
import json
import logging
import os
import sqlite3
import sys
from pathlib import Path
from typing import Any, Iterable, Iterator

TOOLS_DIR = Path(__file__).resolve().parents[1]
if str(TOOLS_DIR) not in sys.path:
    sys.path.insert(0, str(TOOLS_DIR))

import ops_db

HOLDING = "000 Removed"
UNDO_DAYS = 30
NMO_CAO_BOOK = "Clients - NMO-CAO"
_MOVE_GATE = "CASEFORGE_GRAPH_FILE_MOVE_APPROVED"
HIDDEN_STATES = "('removed', 'purged', 'merged')"

log = logging.getLogger(__name__)


class RemovalError(ValueError):
    "Something a person can fix or must know: a wrong name, no reason, a window passed."


def _clean(value: Any, limit: int = 500) -> str:
    return " ".join(str(value or "").split())[:limit]


def _key(value: Any) -> str:
    return _clean(value).casefold()


def _utc_now() -> dt.datetime:
    return dt.datetime.now(dt.timezone.utc)


def _iso(moment: dt.datetime) -> str:
    return moment.astimezone(dt.timezone.utc).isoformat(timespec="seconds").replace("+00:00", "Z")


def _parse(value: str) -> dt.datetime | None:
    try:
        moment = dt.datetime.fromisoformat(str(value).replace("Z", "+00:00"))
    except ValueError:
        return None
    return moment if moment.tzinfo else moment.replace(tzinfo=dt.timezone.utc)




def hidden_ids(db_path: str | Path | None = None) -> set[str]:
    "Matter ids that are removed or purged: every list and search leaves them out."
    with ops_db.connect(db_path) as conn:
        rows = conn.execute(f"SELECT matter_id FROM removed_clients WHERE state IN {HIDDEN_STATES}").fetchall()
    return {str(row[0]) for row in rows}


def is_hidden(matter_id: Any, db_path: str | Path | None = None) -> bool:
    with ops_db.connect(db_path) as conn:
        row = conn.execute(
            f"SELECT 1 FROM removed_clients WHERE matter_id = ? AND state IN {HIDDEN_STATES}", (str(matter_id).strip(),)
        ).fetchone()
    return row is not None


def visible_rows(rows: list[Any], *, matter_id_of=None, db_path: str | Path | None = None) -> list[Any]:
    "``rows`` without the removed clients. Fails open: if the removals cannot be read the rows are"
    if not rows:
        return rows
    try:
        hidden = hidden_ids(db_path)
    except Exception as exc:
        log.warning("removed clients unreadable, nothing hidden: %s", type(exc).__name__)
        return rows
    if not hidden:
        return rows
    get = matter_id_of or (lambda row: row.get("matter_id") if isinstance(row, dict) else None)
    return [row for row in rows if str(get(row) or "").strip() not in hidden]




@contextlib.contextmanager
def _move_approved() -> Iterator[None]:
    "The Graph move gate, on for one call and restored after (same as Case flow's ``unpack`` step's move)."
    before = os.environ.get(_MOVE_GATE)
    os.environ[_MOVE_GATE] = "1"
    try:
        yield
    finally:
        if before is None:
            os.environ.pop(_MOVE_GATE, None)
        else:
            os.environ[_MOVE_GATE] = before


def holding_target(folder_path: str) -> tuple[str, str, str]:
    "``(book, folder name, holding path)`` for a client folder. Refuses NMO-CAO, a path with no book, and a"
    path = str(folder_path or "").strip().strip("/")
    if "/" not in path:
        raise RemovalError("The client has no folder recorded, so nothing was moved.")
    if "/clients live files" not in f"/{path.lower()}":
        raise RemovalError("The recorded folder is not in a client book, so it was left where it is.")
    book, name = path.rsplit("/", 1)
    if book.rsplit("/", 1)[-1] == HOLDING:
        raise RemovalError("The folder is already in holding.")
    if f"/{NMO_CAO_BOOK.lower()}/" in f"/{path.lower()}/":
        raise RemovalError("NMO-CAO is never a holding destination, so the folder was left where it is.")
    return book, name, f"{book}/{HOLDING}/{name}"


def _child_names(path: str, token: str) -> set[str]:
    import graph_files

    return {str(item.get("name") or "").lower() for item in graph_files.list_children(path, access_token=token).get("value", [])}


def move_folder(source: str, target: str) -> None:
    "Move one client folder, never replacing: refused when the target name is already taken."
    import graph_files

    token = graph_files.token()
    target_parent, target_name = target.rsplit("/", 1)
    if target_parent.rsplit("/", 1)[-1] == HOLDING:
        book = target_parent.rsplit("/", 1)[0]
        if HOLDING.lower() not in _child_names(book, token):
            graph_files.create_folder(book, HOLDING, access_token=token)
    if target_name.lower() in _child_names(target_parent, token):
        raise RemovalError(f"A folder named {target_name!r} is already there, so the folder was not moved.")
    with _move_approved():
        graph_files.move_item(source, target, token)


def void_envelopes(matter_id: str) -> list[dict[str, str]]:
    from agents import documenso_envelopes as de

    return de.void_unsent_matter_envelopes(matter_id)


def trash_drafts(matter_id: str, *, client: Any = None) -> list[str]:
    "Move this matter's unsent ``AI DRAFTED`` drafts to Deleted Items. Returns their subjects."
    import urllib.parse

    from vergil import mailbox_drafts

    graph = client or mailbox_drafts._client()
    moved: list[str] = []
    for item in mailbox_drafts.list_drafts(client=graph).get("items", []):
        if str(item.get("matter_id") or "") != str(matter_id):
            continue
        quoted = urllib.parse.quote(str(item["id"]), safe="")
        message = graph.graph("GET", graph.mailbox_path(f"/messages/{quoted}"), params={"$select": "id,isDraft"})
        if message.get("isDraft") is not True:
            continue
        graph.graph("POST", graph.mailbox_path(f"/messages/{quoted}/move"), json_body={"destinationId": "deleteditems"})
        moved.append(str(item.get("subject") or ""))
    mailbox_drafts.clear_cache()
    return moved


def _matter(matter_id: str) -> dict[str, str]:
    import clientdb_sql

    with clientdb_sql.get_connection() as conn:
        cur = conn.cursor()
        cur.execute("SELECT matter_id, canonical_name, live_matter_folder FROM dbo.matters WHERE matter_id = ?", (int(matter_id),))
        row = cur.fetchone()
    if not row:
        raise RemovalError(f"No such matter: {matter_id}.")
    return {"matter_id": str(row[0]), "client_name": _clean(row[1]), "folder": str(row[2] or "").strip()}


def _folder_key(path: Any) -> str:
    "A folder path as the comparison sees it: no OneDrive account prefix, no outer slashes, lower case. The same folder is recorded both"
    text = str(path or "").strip().strip("/")
    if text.lower().startswith("onedrive - ") and "/" in text:
        text = text.split("/", 1)[1]
    return text.strip("/").lower()


def other_matters_recording(folder: str, matter_id: str) -> list[str]:
    "The ids of the OTHER matters whose recorded folder is this one. Empty when none, or when the table cannot be read (the move is then"
    import clientdb_sql

    want = _folder_key(folder)
    if not want:
        return []
    try:
        with clientdb_sql.get_connection() as conn:
            cur = conn.cursor()
            cur.execute("SELECT matter_id, live_matter_folder FROM dbo.matters WHERE live_matter_folder IS NOT NULL AND matter_id <> ?", (int(matter_id),))
            return sorted(str(r[0]) for r in cur.fetchall() if _folder_key(r[1]) == want)
    except Exception:
        return []


def _log(matter_id: str, status: str, summary: str, by: str, db_path: str | Path | None) -> None:
    with ops_db.connect(db_path) as conn:
        ops_db.log_pipeline_event(conn, matter_id=str(matter_id), step="client", status=status, summary=summary, by=by, mode="manual")




def remove(matter_id: Any, *, typed_name: str, reason: str, by: str, db_path: str | Path | None = None) -> dict[str, Any]:
    "Remove one client. Nothing is deleted. Returns what was done and anything that could not be."
    mid = _clean(matter_id, 20)
    who, why = _clean(by, 60), _clean(reason, 500)
    if not mid.isdigit():
        raise RemovalError("matter_id must be a matter number.")
    if not who:
        raise RemovalError("Type your name first.")
    if len(why) < 3:
        raise RemovalError("Say why the client is being removed.")
    matter = _matter(mid)
    if not matter["client_name"] or _key(typed_name) != _key(matter["client_name"]):
        raise RemovalError("The name typed does not match the client's name. Nothing was removed.")

    now = _iso(_utc_now())
    with ops_db.connect(db_path) as conn:
        try:
            cur = conn.execute(
                "INSERT INTO removed_clients (matter_id, client_name, reason, removed_by, removed_utc, folder_from) "
                "VALUES (?, ?, ?, ?, ?, ?)",
                (mid, matter["client_name"], why, who, now, matter["folder"]),
            )
        except sqlite3.IntegrityError as exc:
            raise RemovalError("This client is already removed or merged.") from exc
        removal_id = cur.lastrowid

    done: list[str] = []
    not_done: list[str] = []
    folder_to = ""
    try:
        _book, _name, target = holding_target(matter["folder"])
        sharing = other_matters_recording(matter["folder"], mid)
        if sharing:
            raise RemovalError(f"The folder is also recorded on matter {', '.join(sharing)}, so it was left where it is (moving it would take it from them).")
        move_folder(matter["folder"], target)
        folder_to = target
        done.append(f"Folder moved to {HOLDING}.")
    except RemovalError as exc:
        not_done.append(str(exc))
    except Exception as exc:
        not_done.append(f"The folder could not be moved ({type(exc).__name__}); it is where it was.")
    voided: list[dict[str, str]] = []
    try:
        voided = void_envelopes(mid)
        done.append(f"{len(voided)} unsent Documenso envelope(s) voided.")
    except Exception as exc:
        not_done.append(f"Documenso envelopes could not be checked ({type(exc).__name__}); void any unsent ones by hand.")
    drafts: list[str] = []
    try:
        drafts = trash_drafts(mid)
        done.append(f"{len(drafts)} unsent draft(s) moved to Deleted Items.")
    except Exception as exc:
        not_done.append(f"Outlook drafts could not be checked ({type(exc).__name__}); delete any unsent ones by hand.")

    actions = {"done": done, "not_done": not_done, "envelopes_voided": voided, "drafts_trashed": drafts}
    with ops_db.connect(db_path) as conn:
        conn.execute(
            "UPDATE removed_clients SET folder_to = ?, actions = ? WHERE removal_id = ?",
            (folder_to, json.dumps(actions), removal_id),
        )
    _log(mid, "info", f"Client removed by {who}: {why}", who, db_path)
    return {"matter_id": mid, "client_name": matter["client_name"], "removed_utc": now, **actions, "folder_to": folder_to}


def _open_removal(conn: sqlite3.Connection, matter_id: str) -> sqlite3.Row | None:
    conn.row_factory = sqlite3.Row
    return conn.execute(
        "SELECT * FROM removed_clients WHERE matter_id = ? AND state IN ('removed', 'purged')", (matter_id,)
    ).fetchone()


def undo(matter_id: Any, *, by: str, now: dt.datetime | None = None, db_path: str | Path | None = None) -> dict[str, Any]:
    "Show a removed client again, within ``UNDO_DAYS``, and move the folder back."
    mid, who = _clean(matter_id, 20), _clean(by, 60)
    if not who:
        raise RemovalError("Type your name first.")
    moment = now or _utc_now()
    with ops_db.connect(db_path) as conn:
        row = _open_removal(conn, mid)
    if row is None:
        raise RemovalError("This client is not removed.")
    if row["state"] == "purged":
        raise RemovalError("This client was purged; it cannot be restored.")
    removed = _parse(row["removed_utc"])
    if removed is None or moment - removed > dt.timedelta(days=UNDO_DAYS):
        raise RemovalError(f"Undo is only possible within {UNDO_DAYS} days of removal; ask the owner.")

    cannot: list[str] = []
    if row["folder_to"]:
        try:
            move_folder(row["folder_to"], row["folder_from"])
        except Exception as exc:
            cannot.append(f"The folder could not be moved back ({type(exc).__name__}); it is in {HOLDING}.")
    actions = json.loads(row["actions"] or "{}")
    if actions.get("envelopes_voided"):
        cannot.append("Voided Documenso envelopes cannot be restored; press their step again to remake them.")
    if actions.get("drafts_trashed"):
        cannot.append("Drafts moved to Deleted Items stay there; move them back in Outlook if they are wanted.")
    with ops_db.connect(db_path) as conn:
        conn.execute(
            "UPDATE removed_clients SET state = 'restored', restored_by = ?, restored_utc = ? WHERE removal_id = ?",
            (who, _iso(moment), row["removal_id"]),
        )
    _log(mid, "info", f"Client restored by {who}", who, db_path)
    return {"matter_id": mid, "restored": True, "cannot_restore": cannot}


def _merged_into_name(matter_id: Any) -> str:
    "The name of the client a merge went into, so the Merged list can say which way it went. \"\" when there is no"
    mid = str(matter_id or "").strip()
    if not mid:
        return ""
    try:
        import clientdb_sql

        return str((clientdb_sql.get_client_by_matter_id(mid) or {}).get("canonical_name") or "")
    except Exception:
        return ""


def listing(*, now: dt.datetime | None = None, db_path: str | Path | None = None) -> list[dict[str, Any]]:
    "Every removal, newest first, with its reason and state, for the audit page."
    moment = now or _utc_now()
    with ops_db.connect(db_path) as conn:
        conn.row_factory = sqlite3.Row
        rows = conn.execute("SELECT * FROM removed_clients ORDER BY removed_utc DESC, removal_id DESC").fetchall()
    out = []
    names: dict[str, str] = {}
    for row in rows:
        removed = _parse(row["removed_utc"])
        target = str(row["merged_into"] or "")
        if target not in names:
            names[target] = _merged_into_name(target)
        out.append(
            {
                "matter_id": row["matter_id"],
                "client_name": row["client_name"],
                "reason": row["reason"],
                "removed_by": row["removed_by"],
                "removed_utc": row["removed_utc"],
                "state": row["state"],
                "folder_moved": bool(row["folder_to"]),
                "restored_by": row["restored_by"],
                "restored_utc": row["restored_utc"],
                "purged_utc": row["purged_utc"],
                "purge_note": row["purge_note"],
                "merged_into": row["merged_into"],
                "merged_into_name": names[target],
                "can_undo": row["state"] in ("removed", "merged") and removed is not None and moment - removed <= dt.timedelta(days=UNDO_DAYS),
            }
        )
    return out


def main(argv: Iterable[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    sub = parser.add_subparsers(dest="cmd", required=True)
    sub.add_parser("list", help="every removal and its state")
    args = parser.parse_args(list(argv) if argv is not None else None)
    rows = listing()
    print(json.dumps([{k: r[k] for k in ("matter_id", "state", "removed_utc", "purged_utc")} for r in rows], indent=2))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
