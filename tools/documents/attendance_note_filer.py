#!/usr/bin/env python3
"Move attendance notes waiting in the temporary saved docs folder (and recent ones in Scanned Docs) into the"
from __future__ import annotations

import argparse
import datetime as dt
import hashlib
import io
import json
import logging
import os
import re
import sys
import urllib.parse
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Callable, Iterable

TOOLS_DIR = Path(__file__).resolve().parent.parent
if str(TOOLS_DIR) not in sys.path:
    sys.path.insert(0, str(TOOLS_DIR))

from documents import note_names

log = logging.getLogger(__name__)

SYSTEM_NAME_RE = re.compile(
    r"^(?:AN\(\d{2}\.\d{2}\.\d{2}\)\([^()]*\)|\d{2}\.\d{1,2}\.\d{1,2}-AN-[^()]*?)-(?P<who>[^()]+?) \((?P<matter>\d{1,9})\)(?:-(?:[2-9]|[1-9][0-9]))?\.docx$", re.IGNORECASE
)
AN_NAME_RE = re.compile(r"^(?:AN\(\d{2}\.\d{2}\.\d{2}\)|\d{2}\.\d{1,2}\.\d{1,2}-AN-).*\.docx$", re.IGNORECASE)
SCANNED_DAYS = 14
MAX_READ_BYTES = 2 * 1024 * 1024
MAX_NAME_SUFFIX = note_names.MAX_NAME_SUFFIX
TELEMETRY_EVENT = "attendance_note_filed"
RUN_EVENT = "attendance_note_filer_run"

REASONS = {
    "not_an_attendance_note": "not an attendance note",
    "not_recent": "in Scanned Docs and older than the window",
    "matter_not_found": "the matter id in its name is not on record",
    "name_does_not_match_matter": "the client in its name is not that matter's client",
    "no_matter_on_the_note": "no matter id in its name and no client and case reference on the note",
    "unreadable": "the note could not be read",
    "client_not_certain": "the client on the note is not one exact match",
    "reference_does_not_match": "the case reference on the note is not that client's",
    "surname_not_in_name": "the client's surname is not in the file name",
    "no_attendance_folder": "the client has no attendance-notes folder yet",
    "destination_unreadable": "the client's attendance-notes folder could not be read",
    "different_drive": "the client's folder is on another drive",
    "already_there": "the same file is already in the client's folder",
    "no_free_name": "every name up to -9 is taken in the client's folder",
    "move_failed": "the move was refused or failed",
}


@dataclass
class Plan:
    "One file looked at, and what is (or would be) done with it."

    item_id: str
    name: str
    source: str
    source_folder: str
    action: str = "stay"
    reason: str = ""
    matter_id: str = ""
    route: str = ""
    target_folder: str = ""
    target_name: str = ""
    done: bool = False
    extra: dict[str, Any] = field(default_factory=dict)

    def safe(self) -> dict[str, Any]:
        "PII-safe: no file name, folder name below the book, or client name."
        return {
            "item": item_ref(self.item_id),
            "source": self.source,
            "action": self.action,
            "reason": self.reason,
            "matter_id": self.matter_id,
            "route": self.route,
            "to_book": book_of(self.target_folder),
            "done": self.done,
        }


def item_ref(item_id: str) -> str:
    "A short stable reference for a drive item, for logs: never the name."
    return hashlib.sha256(str(item_id).encode("utf-8")).hexdigest()[:12]


def library_root() -> str:
    import firm_profile

    return firm_profile.load_profile().library_root


def book_of(path: str) -> str:
    "The book (``Clients - Jordan``) a path sits in under the live clients root: the one folder name that never"
    root = library_root().strip("/")
    rest = str(path or "").strip("/")
    if not rest.lower().startswith(root.lower() + "/"):
        return ""
    return rest[len(root) + 1:].split("/", 1)[0]


def _collapse(text: str) -> str:
    return " ".join(str(text or "").split()).casefold()


def name_form(client_name: str) -> str:
    "How a note's file name writes the client: ``SURNAME Forenames``."
    parts = str(client_name or "").split()
    return f"{parts[-1].upper()} {' '.join(parts[:-1])}".strip() if parts else ""


def clean_reference(value: str) -> str:
    return re.sub(r"\s+", "", str(value or "")).upper()


def _parse_when(value: str) -> dt.datetime | None:
    try:
        return dt.datetime.fromisoformat(str(value).replace("Z", "+00:00"))
    except ValueError:
        return None


def is_recent(item: dict[str, Any], now: dt.datetime, days: int) -> bool:
    "Saved (or last changed) within ``days`` of ``now``; an item with no date is not recent."
    stamps = [_parse_when(item.get(k) or "") for k in ("createdDateTime", "lastModifiedDateTime")]
    newest = max((s for s in stamps if s), default=None)
    return bool(newest and now - newest <= dt.timedelta(days=days))




def facts_of_docx(data: bytes) -> dict[str, str]:
    "The ``Client:`` and ``Case Ref:`` boxes of a note's fact table (``create-attendance-note.py``'s layout)."
    from docx import Document

    found: dict[str, str] = {}
    for table in Document(io.BytesIO(data)).tables:
        for row in table.rows:
            for cell in row.cells:
                text = " ".join(cell.text.split())
                for key, label in (("client", "client:"), ("case_ref", "case ref:")):
                    if key not in found and text.lower().startswith(label):
                        found[key] = text[len(label):].strip()
    return found


def identify(
    name: str,
    *,
    lookup_matter: Callable[[str], dict[str, Any] | None],
    read_facts: Callable[[], dict[str, str] | None],
    resolve_exact: Callable[[str], dict[str, Any] | None],
    clean_name: Callable[[str], str],
) -> tuple[str, str, str, dict[str, Any] | None]:
    "``(matter_id, route, reason, row)`` for one attendance note: a matter id and its route when the client is"
    system = SYSTEM_NAME_RE.match(name)
    if system:
        matter_id = system.group("matter")
        row = lookup_matter(matter_id)
        if not row:
            return "", "", "matter_not_found", None
        expected = name_form(clean_name(str(row.get("client_name") or row.get("name") or "")))
        if not expected or _collapse(system.group("who")) != _collapse(expected):
            return "", "", "name_does_not_match_matter", None
        return matter_id, "name", "", row
    try:
        facts = read_facts()
    except Exception:
        return "", "", "unreadable", None
    if facts is None:
        return "", "", "unreadable", None
    client, reference = str(facts.get("client") or "").strip(), clean_reference(facts.get("case_ref") or "")
    if not client or not reference:
        return "", "", "no_matter_on_the_note", None
    row = resolve_exact(client)
    if not row or not str(row.get("matter_id") or "").strip():
        return "", "", "client_not_certain", None
    on_record = clean_name(str(row.get("client_name") or row.get("name") or ""))
    if _collapse(on_record) != _collapse(clean_name(client)):
        return "", "", "client_not_certain", None
    if clean_reference(row.get("company_reference") or row.get("case_reference") or "") != reference:
        return "", "", "reference_does_not_match", None
    surname = on_record.split()[-1] if on_record.split() else ""
    if not surname or not re.search(rf"(?<![a-z]){re.escape(surname.casefold())}(?![a-z])", name.casefold()):
        return "", "", "surname_not_in_name", None
    return str(row["matter_id"]).strip(), "note", "", row


def free_name(name: str, taken: Iterable[str]) -> str:
    "``name``, or with ``-2``, ``-3`` ... before the extension as the uploader numbers a second note; ``\"\"`` when"
    return note_names.free_name(name, taken)




class Live:
    "Graph, the client database, Agwu and the ops database, behind the few calls the filer makes, so the"

    def __init__(self) -> None:
        import graph_files

        self.gf = graph_files
        self._token = ""

    def token(self) -> str:
        if not self._token:
            self._token = self.gf.token()
        return self._token

    def list_files(self, path: str) -> tuple[str, list[dict[str, Any]]]:
        listing = self.gf.list_children(path, access_token=self.token())
        return str(listing.get("drive_id") or ""), [i for i in listing.get("value", []) if "file" in i]

    def read(self, drive_id: str, item: dict[str, Any]) -> bytes | None:
        if int(item.get("size") or 0) > MAX_READ_BYTES:
            return None
        return self.gf.graph_bytes(f"{self.gf.GRAPH}/drives/{drive_id}/items/{item['id']}/content", self.token())

    def lookup_matter(self, matter_id: str) -> dict[str, Any] | None:
        import clientdb_sql

        return clientdb_sql.get_client_by_matter_id(matter_id)

    def resolve_exact(self, client: str) -> dict[str, Any] | None:
        import agwu

        result = agwu.resolve_client(client, caller="attendance_note_filer.identify")
        if result.status == "resolved" and result.top and "exact_search" in result.top.match_sources:
            return result.top.row
        return None

    def destination(self, matter_id: str, row: dict[str, Any]) -> tuple[str, str]:
        "(drive id, folder id) of the matter's attendance folder, from the folder cache only (a sweep)."
        import agwu

        from documents import attendance_note_drafts as drafts

        folder = agwu.resolve_folder(matter_id, allow_live_fallback=False, caller="attendance_note_filer.destination")
        chosen = str(row.get("_attendance_folder") or "")
        from billing import letter_notes

        custom = chosen if letter_notes.is_custom_folder(chosen) else ""
        return drafts.attendance_folder_ids(
            folder, chosen or drafts.order_text_of({**row, "matter_id": row.get("matter_id") or matter_id}), custom_folder=custom
        )

    def folder(self, drive_id: str, folder_id: str) -> tuple[str, list[dict[str, Any]]]:
        "The folder's path under the drive root and its files."
        meta = self.gf.graph_json(f"{self.gf.GRAPH}/drives/{drive_id}/items/{folder_id}", self.token())
        parent = urllib.parse.unquote(str((meta.get("parentReference") or {}).get("path") or ""))
        base = parent.split("root:", 1)[-1].strip("/")
        path = f"{base}/{meta['name']}" if base else str(meta["name"])
        children = self.gf.graph_json(
            f"{self.gf.GRAPH}/drives/{drive_id}/items/{folder_id}/children?$top=999", self.token()
        ).get("value", [])
        return path, list(children)

    def move(self, source: str, target: str) -> dict[str, Any]:
        from documents import virtual_scanner

        return virtual_scanner.move_gated(source, target, self.token())

    def after_move(self, matter_id: str, target_folder: str) -> None:
        from documents import attendance_note_drafts as drafts

        drafts.mark_moved_out_of_unsorted(matter_id, " / ".join([p for p in target_folder.split("/") if p][-3:]))

    def folder_found(self, matter_id: str) -> None:
        "A note left the unsorted folder for the client's own: the reason for any Unsorted notice is gone."
        from documents import attendance_note_drafts as drafts

        drafts.clear_unsorted_notices(matter_id)

    def record(self, event_name: str, metrics: dict[str, Any], written: list[str] | None = None) -> None:
        try:
            import telemetry_sqlite

            telemetry_sqlite.record_runtime_event({
                "timestamp": telemetry_sqlite.utc_now_z(),
                "event_name": event_name,
                "runtime_label": os.environ.get("CASEFORGE_RUNTIME_LABEL", "attendance-note-filer"),
                "model_label": "",
                "command": "attendance_note_filer",
                "files_read": [],
                "files_written": written or [],
                "metrics": metrics,
            })
        except Exception as exc:
            log.warning("telemetry not written (%s)", type(exc).__name__)


def sources(scanned_path: str | None = None) -> list[tuple[str, str]]:
    "(label, folder path) of the places notes wait: the folder unsorted notes are meant to go to, the default"
    from documents import attendance_note_drafts as drafts
    from scanned_docs import scan_rows

    out: list[tuple[str, str]] = []
    seen: set[str] = set()
    for path in (drafts.unsorted_path(), drafts.DEFAULT_UNSORTED_PATH, drafts.LEGACY_UNSORTED_PATH):
        key = path.strip("/").lower()
        if key not in seen:
            seen.add(key)
            out.append(("temporary", path))
    out.append(("scanned", scanned_path or scan_rows.scanned_docs_path()))
    return out


def _folder_missing(exc: BaseException) -> bool:
    return getattr(exc, "code", None) == 404 or "HTTP Error 404" in str(exc)


def plan_all(live: Any, folders: list[tuple[str, str]], *, now: dt.datetime, scanned_days: int = SCANNED_DAYS) -> list[Plan]:
    "Look at every file in ``folders`` and decide each one. Moves nothing."
    from documents import attendance_note_drafts as drafts

    plans: list[Plan] = []
    planned_into: dict[str, set[str]] = {}
    for source, path in folders:
        try:
            drive_id, items = live.list_files(path)
        except Exception as exc:
            if source == "temporary" and _folder_missing(exc):
                continue
            raise
        for item in sorted(items, key=lambda i: str(i.get("name") or "")):
            plan = Plan(item_id=str(item.get("id") or ""), name=str(item.get("name") or ""), source=source, source_folder=path)
            plans.append(plan)
            if not AN_NAME_RE.match(plan.name):
                plan.action, plan.reason = "skip", "not_an_attendance_note"
                continue
            if source == "scanned" and not is_recent(item, now, scanned_days):
                plan.action, plan.reason = "skip", "not_recent"
                continue
            matter_id, route, reason, row = identify(
                plan.name,
                lookup_matter=live.lookup_matter,
                read_facts=lambda item=item, drive_id=drive_id: _facts(live, drive_id, item),
                resolve_exact=live.resolve_exact,
                clean_name=drafts.clean_client_name,
            )
            if not matter_id:
                plan.reason = reason
                continue
            plan.matter_id, plan.route = matter_id, route
            chosen = drafts.folder_choice_for_file(matter_id, plan.name)
            target_drive, target_id = live.destination(matter_id, {**(row or {}), **({"_attendance_folder": chosen} if chosen else {})})
            if not target_id:
                plan.reason = "no_attendance_folder"
                continue
            if target_drive != drive_id:
                plan.reason = "different_drive"
                continue
            try:
                target_folder, children = live.folder(target_drive, target_id)
            except Exception:
                plan.reason = "destination_unreadable"
                continue
            if "attendance" not in target_folder.rsplit("/", 1)[-1].lower() or target_folder.strip("/") == path.strip("/"):
                plan.reason = "no_attendance_folder"
                continue
            mine = ((item.get("file") or {}).get("hashes") or {}).get("quickXorHash")
            if mine and any(((c.get("file") or {}).get("hashes") or {}).get("quickXorHash") == mine for c in children):
                plan.reason = "already_there"
                continue
            taken = {str(c.get("name") or "") for c in children} | planned_into.setdefault(target_folder, set())
            target_name = free_name(plan.name, taken)
            if not target_name:
                plan.reason = "no_free_name"
                continue
            planned_into[target_folder].add(target_name)
            plan.action, plan.target_folder, plan.target_name = "move", target_folder, target_name
    return plans


def _facts(live: Any, drive_id: str, item: dict[str, Any]) -> dict[str, str] | None:
    data = live.read(drive_id, item)
    return facts_of_docx(data) if data else None


def apply(live: Any, plans: list[Plan]) -> None:
    "Make every planned move, one Graph move each, and log it. A failed move leaves the file where it was."
    for plan in plans:
        if plan.action != "move":
            continue
        try:
            live.move(f"{plan.source_folder}/{plan.name}", f"{plan.target_folder}/{plan.target_name}")
        except Exception as exc:
            plan.action, plan.reason = "stay", "move_failed"
            plan.extra["error"] = type(exc).__name__
            continue
        plan.done = True
        live.record(TELEMETRY_EVENT, {**plan.safe(), "from": plan.source}, written=[f"graph:{book_of(plan.target_folder)}"])
    moved: dict[str, int] = {}
    for plan in plans:
        if plan.done:
            moved[plan.matter_id] = moved.get(plan.matter_id, 0) + 1
    for plan in plans:
        if plan.done and plan.source == "temporary" and moved.get(plan.matter_id) == 1:
            live.after_move(plan.matter_id, plan.target_folder)
    for matter_id in sorted({plan.matter_id for plan in plans if plan.done and plan.source == "temporary" and plan.matter_id}):
        live.folder_found(matter_id)


def summary(plans: list[Plan]) -> dict[str, Any]:
    counts: dict[str, int] = {}
    for plan in plans:
        key = "moved" if plan.done else ("planned" if plan.action == "move" else plan.reason or plan.action)
        counts[key] = counts.get(key, 0) + 1
    return counts


def render(plans: list[Plan], *, applied: bool, show_names: bool) -> str:
    lines = []
    verb = "Moved" if applied else "Would move"
    for plan in plans:
        if plan.action == "skip":
            continue
        who = f"matter {plan.matter_id}" if plan.matter_id else "no matter"
        if plan.action == "move" or plan.done:
            if show_names:
                lines.append(f"{verb}: {plan.source_folder}/{plan.name} -> {plan.target_folder}/{plan.target_name} ({who}, by {plan.route})")
            else:
                lines.append(f"{verb}: {plan.source} item {item_ref(plan.item_id)} -> {book_of(plan.target_folder)} attendance folder ({who}, by {plan.route})")
        else:
            label = f"{plan.source_folder}/{plan.name}" if show_names else f"{plan.source} item {item_ref(plan.item_id)}"
            lines.append(f"Stays: {label} ({who}): {REASONS.get(plan.reason, plan.reason)}")
    counts = summary(plans)
    lines.append("Summary: " + (", ".join(f"{k} {v}" for k, v in sorted(counts.items())) or "nothing waiting"))
    return "\n".join(lines)


def run(*, apply_moves: bool = False, scanned_days: int = SCANNED_DAYS, live: Any = None, now: dt.datetime | None = None,
        folders: list[tuple[str, str]] | None = None) -> list[Plan]:
    live = live or Live()
    plans = plan_all(live, folders or sources(), now=now or dt.datetime.now(dt.timezone.utc), scanned_days=scanned_days)
    if apply_moves:
        apply(live, plans)
    live.record(RUN_EVENT, {"applied": apply_moves, **summary(plans)})
    return plans


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__.split("\n\n", 1)[0])
    parser.add_argument("--apply", action="store_true", help="make the moves (default: list them only)")
    parser.add_argument("--scanned-days", type=int, default=SCANNED_DAYS, help=f"Scanned Docs window in days (default {SCANNED_DAYS})")
    parser.add_argument("--show-names", action="store_true", help="print file names and paths (default: matter ids and books only)")
    parser.add_argument("--json", action="store_true", help="print the PII-safe plan as JSON")
    args = parser.parse_args(argv)
    logging.basicConfig(level=logging.WARNING)
    plans = run(apply_moves=args.apply, scanned_days=args.scanned_days)
    if args.json:
        print(json.dumps({"applied": args.apply, "summary": summary(plans), "plans": [p.safe() for p in plans]}, indent=2))
    else:
        print(render(plans, applied=args.apply, show_names=args.show_names))
    return 1 if any(p.reason == "move_failed" for p in plans) else 0


if __name__ == "__main__":
    raise SystemExit(main())
