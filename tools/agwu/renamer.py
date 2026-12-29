#!/usr/bin/env python3
from __future__ import annotations

import os
import re
from contextlib import contextmanager
from typing import Any, Callable, Iterator

APPROVAL_VARIABLE = "CASEFORGE_GRAPH_FILE_MOVE_APPROVED"


def _words(name: str) -> list[str]:
    return [w for w in re.split(r"\s+", re.sub(r"\([^)]*\)?", " ", str(name or "")).strip()) if w]


def surname_of(name: str) -> str:
    words = _words(name)
    return words[-1] if words else ""


def _clean_name(name: str) -> str:
    return " ".join(str(name or "").split())


def _swap_surname(text: str, old: str, new: str) -> str:
    pattern = re.compile(r"(?<![A-Za-z])" + re.escape(old) + r"(?![A-Za-z])", re.I)

    def swap(match: re.Match) -> str:
        seen = match.group(0)
        if seen.isupper():
            return new.upper()
        if seen.islower():
            return new.lower()
        return new[:1].upper() + new[1:].lower() if seen[:1].isupper() else new

    return pattern.sub(swap, text)


class Ports:

    def read_matter(self, matter_id: str) -> dict[str, str]:
        import clientdb_sql

        with clientdb_sql.get_connection() as conn:
            cur = conn.cursor()
            cur.execute("SELECT canonical_name, live_matter_folder, closed_at FROM dbo.matters WHERE matter_id = ?", (int(matter_id),))
            row = cur.fetchone()
        if not row:
            return {}
        return {"name": str(row[0] or ""), "folder": str(row[1] or ""), "closed": str(row[2] or "")}

    def list_children(self, path: str) -> list[dict[str, Any]]:
        import graph_files

        return list(graph_files.list_children(path).get("value", []))

    def billed(self, matter_id: str, source: str, target: str) -> tuple[bool, str]:
        from onboarding.pipeline import billed

        return billed.is_billed(matter_id, source, target)

    def move(self, source: str, target: str) -> None:
        import graph_files

        graph_files.move_item(source, target, graph_files.token())

    def link(self, matter_id: str, new_path: str, old_path: str) -> bool:
        from onboarding.pipeline import new_client

        return new_client.link_record(matter_id, new_path, old_path)

    def edit(self, matter_id: str, field: str, value: str, note: str, by: str) -> None:
        from vergil import client_edits

        client_edits.record_edit(matter_id=matter_id, field_name=field, new_value=value, note=note, edited_by=by)

    def log(self, matter_id: str, source: str, target: str, by: str) -> None:
        try:
            import telemetry_sqlite

            telemetry_sqlite.record_runtime_event(
                {
                    "timestamp": telemetry_sqlite.utc_now_z(), "event_name": "agwu_rename_client", "runtime_label": "agwu.renamer",
                    "model_label": "", "command": "agwu rename-client", "files_read": [], "files_written": [target],
                    "metrics": {"by": by, "matter_id": matter_id, "from": source, "to": target},
                }
            )
        except Exception:
            pass


@contextmanager
def owner_approved_move() -> Iterator[None]:
    before = os.environ.get(APPROVAL_VARIABLE)
    os.environ[APPROVAL_VARIABLE] = "1"
    try:
        yield
    finally:
        if before is None:
            os.environ.pop(APPROVAL_VARIABLE, None)
        else:
            os.environ[APPROVAL_VARIABLE] = before


ARCHIVE_FOLDERS = frozenset({"old"})


def _walk(ports: Ports, folder: str, top: bool = True) -> list[tuple[str, bool]]:
    found: list[tuple[str, bool]] = []
    for item in ports.list_children(folder):
        path = f"{folder}/{item['name']}"
        is_folder = "folder" in item
        if top and is_folder and item["name"].strip().lower() in ARCHIVE_FOLDERS:
            continue
        if is_folder:
            found.extend(_walk(ports, path, top=False))
        found.append((path, is_folder))
    return found


def plan_rename(matter_id: str, new_name: str, *, ports: Ports | None = None) -> dict[str, Any]:
    ports = ports or Ports()
    mid = str(matter_id).strip()
    new = _clean_name(new_name)
    plan: dict[str, Any] = {"ok": False, "why": "", "matter_id": mid, "old_name": "", "new_name": new, "root": {}, "renames": [], "record": []}
    matter = ports.read_matter(mid) if mid.isdigit() else {}
    if not matter:
        plan["why"] = "no such matter"
        return plan
    record_name = _clean_name(matter["name"])
    plan["old_name"] = record_name
    if len(_words(new)) < 2:
        plan["why"] = "the new name needs a first name and a surname"
        return plan
    root = matter["folder"].strip("/")
    if not root:
        plan["why"] = "the matter has no folder on record"
        return plan
    parent, _, folder_name = root.rpartition("/")
    folder_key = " ".join(folder_name.lower().split())
    caught_up = record_name.lower() == new.lower() and folder_key != new.lower()
    if folder_key != record_name.lower() and not caught_up:
        plan["why"] = f"the folder is called {folder_name!r} but the record says {record_name!r}: they are not the same client, or the record is out of step. Nothing was changed."
        return plan
    if folder_key == new.lower() and record_name.lower() == new.lower():
        plan["why"] = "the new name is the one on record and on the folder"
        return plan
    old = _clean_name(folder_name) if caught_up else record_name
    plan["old_name"] = old
    old_surname, new_surname = surname_of(old), surname_of(new)
    taken = {item["name"].lower() for item in ports.list_children(parent)}
    if new.lower() in taken and new.lower() != folder_name.lower():
        plan["why"] = f"a folder called {new!r} already exists beside it; nothing is merged or overwritten"
        return plan
    new_root = f"{parent}/{new}"
    billed, why = ports.billed(mid, root, new_root)
    if billed:
        plan["why"] = str(why)
        return plan
    plan["root"] = {"from": root, "to": new_root}
    if old_surname.lower() != new_surname.lower():
        for path, is_folder in _walk(ports, root):
            head, _, name = path.rpartition("/")
            renamed = _swap_surname(name, old_surname, new_surname)
            if renamed != name:
                plan["renames"].append({"from": path, "to": f"{head}/{renamed}", "folder": is_folder})
        targets = [r["to"].lower() for r in plan["renames"]]
        siblings: dict[str, set[str]] = {}
        for r in plan["renames"]:
            head = r["to"].rpartition("/")[0]
            if head not in siblings:
                siblings[head] = {i["name"].lower() for i in ports.list_children(head)}
        for r in plan["renames"]:
            head, _, name = r["to"].rpartition("/")
            if name.lower() in siblings.get(head, set()) or targets.count(r["to"].lower()) > 1:
                plan["why"] = f"{name!r} already exists in {head.rpartition('/')[2]!r}; nothing is merged or overwritten"
                return plan
    if not caught_up:
        if old_surname.lower() != new_surname.lower():
            plan["record"].append(("name_last", new_surname))
        plan["record"] += [("client_canonical_name", new), ("matter_name", new)]
    plan["ok"] = True
    plan["why"] = "allowed: one client's folder renamed, matter not billed"
    return plan


def apply_rename(plan: dict[str, Any], by: str, *, ports: Ports | None = None) -> dict[str, Any]:
    ports = ports or Ports()
    if not " ".join(str(by or "").split()):
        raise ValueError("who is renaming it is required")
    if not plan.get("ok"):
        raise ValueError(plan.get("why") or "the plan is not allowed")
    mid = plan["matter_id"]
    done: list[str] = []
    try:
        for step in plan["renames"]:
            ports.move(step["from"], step["to"])
            ports.log(mid, step["from"], step["to"], by)
            done.append(step["to"])
        with owner_approved_move():
            ports.move(plan["root"]["from"], plan["root"]["to"])
        ports.log(mid, plan["root"]["from"], plan["root"]["to"], by)
        done.append(plan["root"]["to"])
        ports.link(mid, plan["root"]["to"], plan["root"]["from"])
        note = f"Client renamed from {plan['old_name']} to {plan['new_name']} (agwu rename-client): folder, files and record together."
        for field, value in plan["record"]:
            ports.edit(mid, field, value, note, by)
            done.append(f"record: {field}")
    except Exception as exc:
        return {"renamed": False, "stopped_because": str(exc), "done": done}
    return {"renamed": True, "done": done}


def read_list(text: str) -> list[tuple[str, str]]:
    rows = []
    for line in str(text or "").splitlines():
        line = line.strip()
        if not line or line.startswith("#"):
            continue
        mid, _, name = line.partition("|")
        rows.append((mid.strip(), name.strip()))
    return rows
